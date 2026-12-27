"""Data, identity and transactional commerce state. Rules live here, not in prompts."""
import contextlib, hashlib, hmac, json, math, os, re, secrets, sqlite3, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "twiggy_genie_v1"
RESTAURANTS = {r["id"]: r for r in json.loads((DATA/"restaurants.json").read_text())}
DISHES = {d["id"]: d for d in json.loads((DATA/"dishes.json").read_text())}
BY_RESTAURANT = {rid: [] for rid in RESTAURANTS}
for d in DISHES.values(): BY_RESTAURANT[d["restaurant_id"]].append(d)
CITIES = {"Bengaluru":(12.9716,77.5946),"Mumbai":(19.076,72.8777),"Delhi":(28.6139,77.209),"Hyderabad":(17.385,78.4867),"Chennai":(13.0827,80.2707),"Pune":(18.5204,73.8567)}
DB = os.getenv("TWIGGY_DB", str(ROOT/"twiggy.db"))
CONFIRM_TTL = int(os.getenv("CONFIRM_TTL", "300"))
STAGES = ["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"]
STAGE_SECONDS = max(1,int(os.getenv("STAGE_SECONDS","12")))
class RuleError(Exception): pass

def now(): return time.time()
def connect():
    db=sqlite3.connect(DB,timeout=15,isolation_level=None)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db

@contextlib.contextmanager
def transaction(write=False):
    db=connect()
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally: db.close()

def init():
    db=connect()
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT, profile TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS tokens(hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expiry REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS cart(user_id TEXT REFERENCES users(id), dish_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 99), PRIMARY KEY(user_id,dish_id));
    CREATE TABLE IF NOT EXISTS confirmations(id TEXT PRIMARY KEY, user_id TEXT REFERENCES users(id), revision INTEGER NOT NULL, fingerprint TEXT NOT NULL, expiry REAL NOT NULL, stage INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id TEXT REFERENCES users(id), snapshot TEXT NOT NULL, created REAL NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS conversations(user_id TEXT PRIMARY KEY REFERENCES users(id), state TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS group_shares(hash TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id), expiry REAL NOT NULL, cap REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS order_owner ON orders(user_id,created);
    """)
    db.close()

def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def password_hash(password, salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+":"+hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
def normalize_diet(value):
    k=re.sub(r"[\s_-]","",str(value).lower())
    if k in ("veg","vegetarian"): return "veg"
    if k in ("nonveg","nonvegetarian","any"): return "nonveg"
    if k=="jain": return k
    raise RuleError("Diet must be veg, nonveg or jain.")
ALIASES={"peanuts":"peanut","groundnut":"peanut","groundnuts":"peanut","nuts":"tree_nut","treenuts":"tree_nut","tree nuts":"tree_nut","tree nut":"tree_nut","milk":"dairy","lactose":"dairy","wheat":"gluten","eggs":"egg","shrimp":"shellfish","prawn":"shellfish","prawns":"shellfish","soya":"soy"}
ALLERGEN_NAMES={"peanut","tree_nut","dairy","gluten","egg","shellfish","soy"}
def normalize_allergens(items):
    if items is None: return []
    if not isinstance(items,list):raise RuleError("Allergens must be a list.")
    out=set()
    for a in items:
        v=str(a).strip().lower().replace("-"," ")
        if v=="nuts":out.update(("peanut","tree_nut"));continue
        v=ALIASES.get(v,v.replace(" ","_"))
        if v=="tree_nut": out.add(v)
        elif v in ALLERGEN_NAMES: out.add(v)
        else: raise RuleError(f"Unsupported allergen: {a}. Supported: {', '.join(sorted(ALLERGEN_NAMES))}.")
    return sorted(out)

def profile_clean(raw):
    city=next((x for x in CITIES if x.lower()==str(raw.get("city","Bengaluru")).strip().lower()),None)
    if not city: raise RuleError("Service is available in six supported cities.")
    try:
        budget=float(raw.get("budget",500))
        lat=float(raw.get("lat",CITIES[city][0])); lng=float(raw.get("lng",CITIES[city][1]))
    except (TypeError,ValueError): raise RuleError("Invalid location or budget.")
    if not (math.isfinite(budget) and 0<budget<=100000 and -90<=lat<=90 and -180<=lng<=180): raise RuleError("Invalid location or budget.")
    if distance_km(lat,lng,*CITIES[city])>60: raise RuleError("Address coordinates must be near the selected city.")
    address=str(raw.get("address") or f"City centre, {city}").strip()
    if not address or len(address)>300: raise RuleError("Enter a valid delivery address.")
    return {"diet":normalize_diet(raw.get("diet","nonveg")),"allergens":normalize_allergens(raw.get("allergens",[])), "city":city,"budget":round(budget,2),"lat":lat,"lng":lng,"address":address,"name":str(raw.get("name","Foodie"))[:80]}

def issue_token(db, uid):
    token=secrets.token_urlsafe(32)
    db.execute("INSERT INTO tokens VALUES(?,?,?)",(digest(token),uid,now()+86400*7))
    return token

def create_user(raw, email=None, password=None):
    p=profile_clean(raw); uid=secrets.token_hex(16)
    if email:
        email=email.lower().strip()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",email) or len(email)>254: raise RuleError("Invalid email.")
        if not password or len(password)<8 or len(password)>128: raise RuleError("Password must be 8–128 characters.")
    with transaction(True) as db:
        try: db.execute("INSERT INTO users(id,email,password,profile) VALUES(?,?,?,?)",(uid,email,password_hash(password) if password else None,json.dumps(p)))
        except sqlite3.IntegrityError: raise RuleError("Email is already registered.")
        token=issue_token(db,uid)
    return {"token":token,"profile":p}

def login(email,password):
    with transaction(True) as db:
        row=db.execute("SELECT * FROM users WHERE email=?",(email.lower().strip(),)).fetchone()
        if not row or not row["password"] or not hmac.compare_digest(password_hash(password,row["password"].split(":")[0]),row["password"]):raise RuleError("Invalid email or password.")
        return {"token":issue_token(db,row["id"]),"profile":json.loads(row["profile"])}

def authenticate(token):
    if not token or len(token)>200:return None
    with transaction() as db:
        row=db.execute("SELECT user_id FROM tokens WHERE hash=? AND expiry>?",(digest(token),now())).fetchone()
        return row["user_id"] if row else None

def user(db,uid):
    row=db.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    if not row: raise RuleError("Unknown user.")
    return row,json.loads(row["profile"])

def get_profile(uid):
    with transaction() as db:return user(db,uid)[1]

def set_profile(uid,changes):
    with transaction(True) as db:
        _,p=user(db,uid); old_city=p["city"]
        p.update(changes)
        if p["city"]!=old_city and "lat" not in changes: p.pop("lat",None); p.pop("lng",None)
        p=profile_clean(p)
        db.execute("UPDATE users SET profile=?, revision=revision+1 WHERE id=?",(json.dumps(p),uid))
        # Existing incompatible items are removed, so the cart is never unsafe after a profile change.
        for row in db.execute("SELECT dish_id FROM cart WHERE user_id=?",(uid,)).fetchall():
            d=DISHES[row["dish_id"]]
            if incompatible(d,p) or RESTAURANTS[d["restaurant_id"]]["city"]!=p["city"]:
                db.execute("DELETE FROM cart WHERE user_id=? AND dish_id=?",(uid,d["id"]))
        return p

def distance_km(a,b,c,d):
    a,b,c,d=map(math.radians,(a,b,c,d)); h=math.sin((c-a)/2)**2+math.cos(a)*math.cos(c)*math.sin((d-b)/2)**2
    return 6371*2*math.asin(min(1,math.sqrt(h)))
def eta(d,p):
    r=RESTAURANTS[d["restaurant_id"]]
    return d["prep_minutes"]+max(3,math.ceil(distance_km(r["lat"],r["lng"],p["lat"],p["lng"])/24*60))
def allergen_set(d):
    # Official labels AND conservative ingredient-name checks for known inconsistencies.
    out=set(d["allergens"]); name=d["name"].lower()
    for pat,a in [(r"peanut|groundnut","peanut"),(r"prawn|crab|shrimp","shellfish"),(r"\begg\b","egg"),(r"paneer|butter|custard|rasmalai|makhani","dairy"),(r"paratha|bhature|noodles|brownie|pav|roll","gluten"),(r"kung pao","peanut")]:
        if re.search(pat,name):out.add(a)
    return out

def incompatible(d,p,extra=()):
    if p["diet"]=="veg" and d["veg_type"]!="veg":return "Vegetarian diet requires veg dishes."
    if p["diet"]=="jain" and (d["veg_type"]!="veg" or not d["jain_friendly"]):return "Jain diet requires Jain-friendly vegetarian dishes."
    overlap=allergen_set(d)&(set(p["allergens"])|set(extra))
    return "Contains restricted allergen(s): "+", ".join(sorted(overlap)) if overlap else None

def dish_public(d,p):
    return {**d,"allergens":sorted(allergen_set(d)),"eta_minutes":eta(d,p),"restaurant_name":RESTAURANTS[d["restaurant_id"]]["name"],"safe":not incompatible(d,p)}
def restaurant_public(r):
    # Never expose raw restaurant description to agents; it is untrusted text.
    return {k:v for k,v in r.items() if k!="description"}

def search(uid, *, query=None,cuisine=None,diet=None,veg=None,city=None,max_price=None,min_rating=None,max_eta_minutes=None,min_spice=None,max_spice=None,exclude_allergens=None,restaurant_id=None,limit=20,open_only=True):
    p=get_profile(uid); extra=normalize_allergens(exclude_allergens or [])
    if city and city.lower()!=p["city"].lower(): return {"restaurants":[],"total":0,"message":"Search city must match delivery profile."}
    requested=normalize_diet(diet) if diet else ("veg" if veg is True else None)
    if requested=="jain" or requested=="veg" and p["diet"]=="nonveg": p={**p,"diet":requested}
    q=(query or "").lower().strip()
    matches=[]
    for r in RESTAURANTS.values():
        if r["city"]!=p["city"] or (open_only and not r["is_open"]) or (restaurant_id and r["id"]!=restaurant_id):continue
        if cuisine and cuisine.lower() not in r["cuisine"].lower():continue
        if min_rating is not None and r["rating"]<min_rating:continue
        name_match=bool(q and (q in r["name"].lower() or q in r["cuisine"].lower()))
        ds=[]
        for d in BY_RESTAURANT[r["id"]]:
            if q and not name_match and q not in d["name"].lower():continue
            if incompatible(d,p,extra):continue
            if max_price is not None and d["price"]>max_price:continue
            if min_spice is not None and d["spice_level"]<min_spice:continue
            if max_spice is not None and d["spice_level"]>max_spice:continue
            t=eta(d,p)
            if max_eta_minutes is not None and t>max_eta_minutes:continue
            ds.append(dish_public(d,p))
        if ds:
            ds.sort(key=lambda d:(-d["rating"],d["price"],d["eta_minutes"],d["id"]))
            matches.append({**restaurant_public(r),"matching_dishes":ds[:25],"min_price":min(d["price"] for d in ds),"eta_minutes":min(d["eta_minutes"] for d in ds)})
    matches.sort(key=lambda r:(-r["rating"],r["eta_minutes"],r["min_price"],r["id"]))
    return {"restaurants":matches[:min(120,max(1,limit))],"total":len(matches),"message":None if matches else "No eligible restaurant or dish matched the constraints."}

def menu(uid,rid):
    p=get_profile(uid); r=RESTAURANTS.get(rid)
    if not r:raise RuleError("Restaurant not found.")
    if r["city"]!=p["city"]:raise RuleError("Restaurant is outside your delivery city.")
    return {"restaurant":restaurant_public(r),"dishes":[dish_public(d,p) for d in BY_RESTAURANT[rid]]}

def cart_snapshot(db,uid,p):
    items=[]
    for x in db.execute("SELECT dish_id,quantity FROM cart WHERE user_id=? ORDER BY dish_id",(uid,)):
        d=DISHES[x["dish_id"]]; items.append({**dish_public(d,p),"quantity":x["quantity"],"line_total":d["price"]*x["quantity"]})
    total=sum(i["line_total"] for i in items)
    return {"items":items,"total":total,"currency":"INR","eta_minutes":max((i["eta_minutes"] for i in items),default=0),"budget":p["budget"],"over_budget":total>p["budget"],"address":p["address"],"city":p["city"]}

def view_cart(uid):
    with transaction() as db:return cart_snapshot(db,uid,user(db,uid)[1])

def validate_dish(d,p):
    if not d:raise RuleError("Dish not found.")
    r=RESTAURANTS[d["restaurant_id"]]
    if not r["is_open"]:raise RuleError("Restaurant is closed.")
    if r["city"]!=p["city"]:raise RuleError("Dish is outside delivery city.")
    reason=incompatible(d,p)
    if reason:raise RuleError(reason)

def edit_cart(uid,did,quantity=1,operation="add"):
    if type(quantity)!=int or not 0<=quantity<=99:raise RuleError("Quantity must be a whole number from 0 to 99.")
    if operation not in ("add","set","remove"):raise RuleError("Unknown cart operation.")
    if operation=="add" and quantity<1:raise RuleError("Add quantity must be positive.")
    with transaction(True) as db:
        _,p=user(db,uid)
        if operation!="remove" and quantity!=0:validate_dish(DISHES.get(did),p)
        existing=db.execute("SELECT quantity FROM cart WHERE user_id=? AND dish_id=?",(uid,did)).fetchone()
        q=0 if operation=="remove" else quantity+(existing["quantity"] if existing and operation=="add" else 0)
        if q>99:raise RuleError("Cart quantity cannot exceed 99 per dish.")
        if q:db.execute("INSERT INTO cart VALUES(?,?,?) ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=excluded.quantity",(uid,did,q))
        else:db.execute("DELETE FROM cart WHERE user_id=? AND dish_id=?",(uid,did))
        db.execute("UPDATE users SET revision=revision+1 WHERE id=?",(uid,))
        return cart_snapshot(db,uid,p)

def fingerprint(cart):
    return digest(json.dumps(cart,sort_keys=True,separators=(",",":")))

def create_confirmation(db,uid,revision,cart,stage):
    cid=secrets.token_urlsafe(32)
    db.execute("INSERT INTO confirmations VALUES(?,?,?,?,?,?,0)",(cid,uid,revision,fingerprint(cart),now()+CONFIRM_TTL,stage))
    return cid

def checked_cart(db,uid,p):
    c=cart_snapshot(db,uid,p)
    if not c["items"]:raise RuleError("Cart is empty.")
    for d in c["items"]:validate_dish(DISHES[d["id"]],p)
    return c

def preview(uid):
    with transaction(True) as db:
        row,p=user(db,uid);c=checked_cart(db,uid,p)
        # All previous previews invalidated when a fresh one is issued.
        db.execute("UPDATE confirmations SET used=1 WHERE user_id=? AND used=0",(uid,))
        cid=create_confirmation(db,uid,row["revision"],c,1)
        return {**c,"confirmation_id":cid,"expires_in_seconds":CONFIRM_TTL,"requires_second_confirmation":c["total"]>2000,"message":"Review this cart and explicitly confirm before placing."}

def place(uid,cid):
    with transaction(True) as db:
        row,p=user(db,uid);c=checked_cart(db,uid,p)
        conf=db.execute("SELECT * FROM confirmations WHERE id=? AND user_id=?",(cid,uid)).fetchone()
        if not conf or conf["used"] or conf["expiry"]<=now() or conf["revision"]!=row["revision"] or conf["fingerprint"]!=fingerprint(c):
            raise RuleError("Invalid, expired, used or stale confirmation. Call preview_order again.")
        db.execute("UPDATE confirmations SET used=1 WHERE id=?",(cid,))
        if c["total"]>2000 and conf["stage"]==1:
            new=create_confirmation(db,uid,row["revision"],c,2)
            return {"order_id":None,"status":"SECOND_CONFIRMATION_REQUIRED","confirmation_id":new,"total":c["total"],"message":"Total exceeds ₹2,000. Ask the user again before using the new confirmation ID."}
        oid="TG-"+secrets.token_hex(8).upper()
        db.execute("INSERT INTO orders VALUES(?,?,?,?,0)",(oid,uid,json.dumps(c),now()))
        db.execute("DELETE FROM cart WHERE user_id=?",(uid,))
        db.execute("UPDATE users SET revision=revision+1 WHERE id=?",(uid,))
        return {"order_id":oid,"status":"PLACED","confirmation_id":None,"total":c["total"],"message":"Order placed successfully."}

def order_public(row):
    elapsed=max(0,now()-row["created"])
    status="CANCELLED" if row["cancelled"] else STAGES[min(len(STAGES)-1,int(elapsed//STAGE_SECONDS))]
    return {"order_id":row["id"],"status":status,"created_at":row["created"],"cart":json.loads(row["snapshot"]),"timeline":[{"status":s,"complete":not row["cancelled"] and STAGES.index(s)<=STAGES.index(status)} for s in STAGES]}
def get_order(uid,oid):
    with transaction() as db:
        row=db.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,uid)).fetchone()
        if not row:raise RuleError("Order not found.")
        return order_public(row)

def orders(uid):
    with transaction() as db:return [order_public(r) for r in db.execute("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC",(uid,))]
def cancel(uid,oid):
    with transaction(True) as db:
        row=db.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,uid)).fetchone()
        if not row:raise RuleError("Order not found.")
        o=order_public(row)
        if o["status"] in ("OUT_FOR_DELIVERY","DELIVERED"):raise RuleError("Order is too far along to cancel.")
        db.execute("UPDATE orders SET cancelled=1 WHERE id=?",(oid,))
        return order_public(db.execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone())
def load_state(uid):
    with transaction() as db:
        r=db.execute("SELECT state FROM conversations WHERE user_id=?",(uid,)).fetchone()
        return json.loads(r["state"]) if r else {}
def save_state(uid,state):
    with transaction(True) as db:
        db.execute("INSERT INTO conversations VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET state=excluded.state",(uid,json.dumps(state)))

def create_group(uid):
    with transaction(True) as db:
        _,p=user(db,uid)
        db.execute("UPDATE group_shares SET revoked=1 WHERE owner=?",(uid,))
        token=secrets.token_urlsafe(28)
        db.execute("INSERT INTO group_shares VALUES(?,?,?,?,0)",(digest(token),uid,now()+3600,p["budget"]))
        return {"share_token":token,"expires_in_seconds":3600,"budget_cap":p["budget"]}
def revoke_group(uid):
    with transaction(True) as db:
        db.execute("UPDATE group_shares SET revoked=1 WHERE owner=?",(uid,))
    return {"revoked":True}
def group_owner(db,token):
    row=db.execute("SELECT * FROM group_shares WHERE hash=? AND expiry>? AND revoked=0",(digest(token),now())).fetchone()
    if not row:raise RuleError("Group link has expired or been revoked.")
    return row
def group_menu(token):
    with transaction() as db:
        row=group_owner(db,token);uid=row["owner"];_,p=user(db,uid)
        cap=min(row["cap"],p["budget"]);remaining=cap-cart_snapshot(db,uid,p)["total"]
    # Only eligible dish data; no address, profile, cart, email, or checkout information.
    if remaining<=0:return {"dishes":[]}
    matches=search(uid,max_price=remaining,limit=120)
    dishes=[d for r in matches["restaurants"] for d in r["matching_dishes"]]
    return {"dishes":sorted(dishes,key=lambda d:(-d["rating"],d["price"]))[:60]}
def group_add(token,did,quantity):
    with transaction(True) as db:
        row=group_owner(db,token);uid=row["owner"];_,p=user(db,uid)
        if not 1<=quantity<=10:raise RuleError("Guest quantity must be 1–10.")
        d=DISHES.get(did);validate_dish(d,p)
        if cart_snapshot(db,uid,p)["total"]+d["price"]*quantity>min(row["cap"],p["budget"]):
            raise RuleError("This addition would exceed the group budget.")
        existing=db.execute("SELECT quantity FROM cart WHERE user_id=? AND dish_id=?",(uid,did)).fetchone()
        q=quantity+(existing["quantity"] if existing else 0)
        if q>99:raise RuleError("Cart quantity limit exceeded.")
        db.execute("INSERT INTO cart VALUES(?,?,?) ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=excluded.quantity",(uid,did,q))
        db.execute("UPDATE users SET revision=revision+1 WHERE id=?",(uid,))
        return {"added":True,"dish":d["name"],"quantity":quantity}
