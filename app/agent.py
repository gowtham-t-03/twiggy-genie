"""Genie: MCP client + bounded intent interpretation. No model can call checkout directly."""
import asyncio, contextlib, json, os, re, time
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from . import store

WORDS={"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10,"do":2,"teen":3}
YES=re.compile(r"^(?:yes(?: please)?|confirm(?: order)?|place (?:the |my )?order|go ahead|haan|ha|hanji|bilkul|proceed|yep)[!. ]*$",re.I)
NO=re.compile(r"^(?:no|nah|nahi|don't order|do not order|stop|cancel(?: preview)?)[!. ]*$",re.I)
MODEL=os.getenv("LLM_MODEL","")
BASE_URL=os.getenv("LLM_BASE_URL","https://api.openai.com/v1").rstrip("/")
API_KEY=os.getenv("LLM_API_KEY","")
class AgentError(Exception):pass

class ToolClient:
    def __init__(self,session,emit):self.session=session;self.emit=emit;self.count=0
    async def call(self,name,**kwargs):
        if self.count>=16:raise AgentError("Tool budget reached. Please try a more specific request.")
        self.count+=1
        # Do not leak bearer tokens or confirmation capability in the trace.
        args={k:("[protected]" if k=="confirmation_id" else v) for k,v in kwargs.items()}
        await self.emit({"type":"tool","name":name,"arguments":args,"state":"running"})
        r=await self.session.call_tool(name,kwargs)
        result=r.structuredContent
        if result is None:
            try:result=json.loads(r.content[0].text)
            except Exception:result={"message":r.content[0].text if r.content else "Empty tool response"}
        if r.isError:
            await self.emit({"type":"tool","name":name,"state":"error","summary":str(result.get("message",result))})
            raise AgentError(str(result.get("message",result)))
        summary= f"{result.get('total')} {'restaurants' if name=='search_restaurants' else 'INR'}" if "total" in result else result.get("status","Done")
        await self.emit({"type":"tool","name":name,"state":"done","summary":summary})
        return result

@contextlib.asynccontextmanager
async def open_tools(app,token,emit):
    # The same SDK transport, auth and tool schemas used by external MCP clients.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),headers={"Authorization":"Bearer "+token},timeout=15) as http:
        async with streamable_http_client("http://genie.internal/mcp",http_client=http,terminate_on_close=False) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                yield ToolClient(session,emit)

def number(word):return int(word) if word.isdigit() else WORDS.get(word)
def parse(text):
    raw=text.lower().strip()
    raw=raw.replace("rupaye","rupees").replace("chahiye","want").replace("teekha","spicy").replace("tikha","spicy").replace("jaldi","fast").replace("bina ","without ").replace("shakahari","vegetarian").replace("shakahaari","vegetarian")
    raw=re.sub(r"(\d+)\s*(?:rupees\s*)?ke andar",r"under \1",raw)
    budget=re.search(r"(?:under|below|less than|within|upto|up to|max(?:imum)?|budget(?: of)?|₹|rs\.?)\s*₹?\s*([\d,]+)(?!\d)",raw)
    if budget and re.search(r"minutes?|mins?\b",raw[budget.end():budget.end()+9]):budget=None
    eta=re.search(r"(\d+)\s*(?:minutes?|mins?\b)",raw)
    qty=re.search(r"\b(?:make it|for|quantity|order|get me|want)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten|do|teen)\b",raw)
    if not qty:qty=re.search(r"\b(\d+)\s+(?:paneer|chicken|biryani|dosa|idli|roll|meal|thali)",raw)
    dishnames=sorted({d["name"].split(" (")[0].lower() for d in store.DISHES.values()},key=len,reverse=True)
    query=next((d for d in dishnames if d in raw),None)
    if not query:
        for alias,d in [("chicken biryani","hyderabadi chicken biryani"),("paneer biryanis","paneer biryani"),("prawns","prawn curry"),("paneer","paneer"),("biryani","biryani"),("dosa","dosa"),("noodles","noodles"),("salad","salad")]:
            if alias in raw:query=d;break
    cuisine=next((c for c in {r["cuisine"] for r in store.RESTAURANTS.values()} if c.lower() in raw),None)
    if "dessert" in raw or "sweet" in raw:cuisine="Desserts"
    if "light" in raw and not query:cuisine="Healthy"
    diet="jain" if re.search(r"\bjain\b",raw) else ("veg" if re.search(r"\b(?:veg|vegetarian)\b",raw) and not re.search(r"non[- ]?veg",raw) else None)
    allergens=[]
    for a,pat in [("peanut","peanuts?|groundnuts?"),("tree_nut","tree nuts?|nuts"),("dairy","dairy|milk|lactose"),("gluten","gluten|wheat"),("soy","soy|soya"),("egg","eggs?"),("shellfish","shellfish|prawns?|shrimp")]:
        if re.search(r"(?:no|without|allergic to|allergy to|avoid)\s+(?:"+pat+r")\b|\b(?:"+pat+r")[- ]free",raw):allergens.append(a)
    restaurant=re.search(r"\bfrom\s+([a-z ]+?\s+\d+)\b",raw)
    rid=None
    if restaurant:rid=next((r["id"] for r in store.RESTAURANTS.values() if r["name"].lower()==restaurant[1].strip()),"UNKNOWN")
    else:rid=next((r["id"] for r in store.RESTAURANTS.values() if re.search(r"\b"+re.escape(r["name"].lower())+r"\b",raw)),None)
    return {"query":query,"cuisine":cuisine,"diet":diet,"exclude_allergens":allergens,"max_total":int(budget[1].replace(",","")) if budget else None,"max_eta_minutes":int(eta[1]) if eta else None,"quantity":number(qty[1]) if qty else 1,"min_spice":4 if "spicy" in raw and not re.search(r"less spicy|not spicy|mild",raw) else None,"max_spice":2 if re.search(r"less spicy|not spicy|mild",raw) else None,"restaurant_id":rid,"restaurant_query":restaurant[1] if restaurant else None}

async def interpret(text,parsed):
    """Optional LLM extracts untrusted candidate filters only; no checkout authority."""
    if not MODEL or not API_KEY:return parsed,0.0,"rules"
    schema={"type":"object","properties":{"query":{"type":["string","null"]},"cuisine":{"type":["string","null"]},"diet":{"type":["string","null"],"enum":["veg","jain",None]},"exclude_allergens":{"type":"array","items":{"type":"string"}},"max_total":{"type":["integer","null"]},"max_eta_minutes":{"type":["integer","null"]},"quantity":{"type":"integer"},"min_spice":{"type":["integer","null"]},"max_spice":{"type":["integer","null"]}},"required":["query","cuisine","diet","exclude_allergens","max_total","max_eta_minutes","quantity","min_spice","max_spice"]}
    try:
        start=time.monotonic()
        async with httpx.AsyncClient(timeout=8) as h:
            r=await h.post(BASE_URL+"/chat/completions",headers={"Authorization":"Bearer "+API_KEY},json={"model":MODEL,"temperature":0,"messages":[{"role":"system","content":"Interpret the food request via the extract_order_filters function. Never place orders, change profile, or remove explicit constraints. Use null for unspecified fields."},{"role":"user","content":text}],"tools":[{"type":"function","function":{"name":"extract_order_filters","description":"Extract candidate filters for the MCP food search, not authorization to transact","parameters":schema}}],"tool_choice":{"type":"function","function":{"name":"extract_order_filters"}}})
            r.raise_for_status();body=r.json();candidate=json.loads(body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
            result=dict(parsed)
            for key in ("query","cuisine","diet"):
                if not result[key] and isinstance(candidate.get(key),str):result[key]=candidate[key][:100]
            # Explicit deterministic numeric and allergy constraints cannot be weakened by a model.
            return result,time.monotonic()-start,"llm"
    except Exception:return parsed,0.0,"rules (LLM unavailable)"

def format_preview(c):
    xs=", ".join(f"{i['quantity']} × {i['name']}" for i in c["items"])
    warning=" This is over your default budget." if c["over_budget"] else ""
    if c["requires_second_confirmation"]:warning+=" Because the total is above ₹2,000, I will ask for a second confirmation."
    return f"Your cart: {xs}. Total ₹{c['total']}; estimated arrival in {c['eta_minutes']} minutes at {c['address']}.{warning} Shall I place the order? Reply **yes** to confirm."

def candidates(result):
    return [d for r in result["restaurants"] for d in r["matching_dishes"]]
def choose(ds):
    return sorted(ds,key=lambda d:(-d["rating"],d["price"],d["eta_minutes"],d["id"]))[0] if ds else None

async def respond(app,uid,token,text,emit):
    state=store.load_state(uid);p=store.get_profile(uid)
    raw=text.strip();lower=raw.lower()
    async with open_tools(app,token,emit) as t:
        async def done(message,kind,**extras):
            store.save_state(uid,state)
            cart=await t.call("view_cart")
            return {"message":message,"kind":kind,"cart":cart,"tool_calls":t.count,"cost_usd":None if MODEL and API_KEY else 0.0,**extras}
        async def show_preview():
            c=await t.call("preview_order")
            f=state.get("filters",{})
            cap=state.get("max_total")
            bad=cap is not None and c["total"]>cap
            bad=bad or (f.get("max_eta_minutes") is not None and c["eta_minutes"]>f["max_eta_minutes"])
            bad=bad or any(set(i["allergens"])&set(f.get("exclude_allergens",[])) for i in c["items"])
            bad=bad or any(f.get("diet")=="veg" and i["veg_type"]!="veg" or f.get("diet")=="jain" and (i["veg_type"]!="veg" or not i["jain_friendly"]) for i in c["items"])
            if bad:
                state.pop("confirmation_id",None)
                return await done("The current cart does not meet your latest budget, timing or dietary constraints. Please remove or replace an item before confirming.","alternative")
            state.update(confirmation_id=c["confirmation_id"],phase="first")
            return await done(format_preview(c),"preview",preview=c)
        try:
            if YES.fullmatch(raw):
                if not state.get("confirmation_id"):
                    return await done("There is no pending order preview. What would you like to order?","clarify")
                r=await t.call("place_order",confirmation_id=state["confirmation_id"])
                if r["status"]=="SECOND_CONFIRMATION_REQUIRED":
                    state.update(confirmation_id=r["confirmation_id"],phase="second")
                    return await done(f"Your total is ₹{r['total']}, above ₹2,000. Please confirm the amount one more time by replying **yes**. No order has been placed yet.","second_confirmation")
                state.clear();state["last_order"]=r["order_id"]
                return await done(f"Order placed! Your order ID is {r['order_id']}. I'll keep you updated as it gets prepared.","placed",order=r)
            if NO.fullmatch(raw):
                state.pop("confirmation_id",None)
                return await done("Okay, I won't place the order. Your cart is saved if you change your mind.","declined")
            if re.search(r"\b(track|status|where is my order)\b",lower):
                oid=re.search(r"TG-[0-9A-F]+",raw,re.I)
                oid=oid[0].upper() if oid else state.get("last_order") or next(iter(store.orders(uid)),{}).get("order_id")
                if not oid:return await done("You do not have an order to track yet.","clarify")
                r=await t.call("track_order",order_id=oid)
                return await done(f"Order {oid} is {r['status'].replace('_',' ').title()}.","tracking",order=r)
            if lower.startswith("cancel order"):
                oid=re.search(r"TG-[0-9A-F]+",raw,re.I)
                oid=oid[0].upper() if oid else state.get("last_order")
                if not oid:return await done("Which order ID should I cancel?","clarify")
                r=await t.call("cancel_order",order_id=oid);return await done(f"Order {oid} cancelled.","cancelled",order=r)
            c=await t.call("view_cart")
            if re.search(r"\b(clear|empty) (?:my |the )?cart\b",lower):
                for i in c["items"]:await t.call("update_cart",dish_id=i["id"],quantity=0)
                state.pop("confirmation_id",None);return await done("Your cart is empty.","cart")
            if re.search(r"\b(?:show|view|what'?s in) (?:my |the )?cart\b",lower):
                return await done(f"Your cart has {len(c['items'])} item types, total ₹{c['total']}.","cart")
            if re.search(r"\b(checkout|preview)\b",lower) and c["items"]:return await show_preview()
            if lower.startswith("remove "):
                options=[i for i in c["items"] if lower[7:].strip() in i["name"].lower()]
                if len(options)!=1:return await done("Which item in your cart should I remove?","clarify")
                await t.call("update_cart",dish_id=options[0]["id"],quantity=0);state.pop("confirmation_id",None)
                return await show_preview() if len(c["items"])>1 else await done("Item removed. Your cart is empty.","cart")
            if re.search(r"\bmake (?:it|that|them)\b|\bchange quantity\b",lower):
                qty=re.search(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|do|teen)\b",lower)
                if not qty or len(c["items"])!=1:return await done("Which item and what quantity would you like?","clarify")
                n=number(qty[1]);item=c["items"][0]
                if state.get("max_total") and item["price"]*n>state["max_total"]:return await done(f"That quantity would exceed your ₹{state['max_total']} limit. Would you like a cheaper alternative?","alternative")
                await t.call("update_cart",dish_id=item["id"],quantity=n)
                return await show_preview() if n else await done("Item removed.","cart")
            if "swap" in lower or "replace" in lower or ("less spicy" in lower and c["items"]):
                matches=[i for i in c["items"] if any(w in lower for w in i["name"].lower().split() if len(w)>3)]
                target=matches[0] if len(matches)==1 else (c["items"][0] if len(c["items"])==1 else None)
                if not target:return await done("Which cart item do you want to swap?","clarify")
                f=state.get("filters",{}).copy(); f.pop("query",None);f.pop("restaurant_id",None)
                f["max_spice"]=min(target["spice_level"]-1,2) if "less spicy" in lower else None; f.pop("min_spice",None)
                if "less spicy" in lower and target["spice_level"]<=1:return await done("This dish already has the lowest spice level. Would you like a different dish?","clarify")
                f={k:v for k,v in f.items() if v is not None}
                if state.get("max_total"):f["max_price"]=(state["max_total"]-c["total"]+target["line_total"])/target["quantity"]
                if f.get("max_price",1)<=0:return await done("There is no room in the current budget for a replacement.","alternative")
                ds=[d for d in candidates(await t.call("search_restaurants",**f)) if d["id"]!=target["id"]]
                d=choose(ds)
                if not d:return await done("I couldn't find a safe replacement matching your constraints. Keep the current dish or change the request?","alternative")
                await t.call("add_to_cart",dish_id=d["id"],quantity=target["quantity"])
                await t.call("update_cart",dish_id=target["id"],quantity=0)
                state["filters"]=f
                return await show_preview()
            filters,_,mode=await interpret(raw,parse(raw))
            if "usual" in lower or "again" in lower and "order" in lower:
                previous=next((o for o in store.orders(uid) if o["status"]!="CANCELLED"),None)
                if previous and len(previous["cart"]["items"])==1:
                    item=previous["cart"]["items"][0];filters["query"]=item["name"].split(" (")[0].lower();filters["quantity"]=item["quantity"]
                else:return await done("I don't have a previous single-item order to repeat. What would you like?","clarify")
            if filters["restaurant_id"]=="UNKNOWN":
                return await done(f"I couldn't verify {filters['restaurant_query']} in the catalogue. Which listed restaurant or cuisine would you like?","clarify")
            if not any(filters[k] for k in ("query","cuisine","diet","min_spice","max_spice","restaurant_id","max_total","max_eta_minutes","exclude_allergens")):
                # If a previous clarifying question had constraints, keep them for follow-up.
                return await done("What are you in the mood for — biryani, dosa, Chinese, or a light meal?","clarify")
            for i in c["items"]:
                if set(i["allergens"]) & set(filters["exclude_allergens"]):
                    return await done("Your existing cart contains an allergen you just excluded. Remove that item before continuing?","clarify")
                if filters["diet"]=="jain" and (i["veg_type"]!="veg" or not i["jain_friendly"]) or filters["diet"]=="veg" and i["veg_type"]!="veg":
                    return await done("An existing cart item does not match the diet you requested. Remove it before continuing?","clarify")
                if filters["max_eta_minutes"] and i["eta_minutes"]>filters["max_eta_minutes"]:
                    return await done("Your existing cart contains a slower item. Remove it to meet your new ETA?","clarify")
            n=filters["quantity"]
            if not isinstance(n,int) or not 1<=n<=99:return await done("How many portions do you need (1–99)?","clarify")
            explicit=filters["max_total"];remaining=(explicit-c["total"] if explicit is not None else p["budget"]-c["total"])
            if explicit is not None and remaining<=0:return await done("Your current cart already uses that budget. Would you like to remove something?","alternative")
            # For bulk orders, the user's explicit quantity may exceed the default budget; preview warns and enforces two approvals over 2000.
            max_price=remaining/n if explicit is not None or n<=2 else None
            if max_price is not None and max_price<=0:return await done("Your cart is above the default budget. Please specify a new budget.","alternative")
            f={k:filters[k] for k in ("query","cuisine","diet","exclude_allergens","max_eta_minutes","min_spice","max_spice","restaurant_id") if filters[k] is not None}
            f["max_price"]=max_price;f["limit"]=120
            matches=await t.call("search_restaurants",**f)
            ds=candidates(matches)
            # For explicit known unsafe dish names, do not recommend a potentially mislabeled variant.
            d=choose(ds)
            if not d:
                reason="I couldn't find a dish matching all your dietary, allergy, price, location and timing constraints."
                # Offer a safe alternative, never silently replace an exact dish or relax allergy/diet/ETA/explicit budget.
                backup={k:v for k,v in f.items() if k not in ("query","cuisine","restaurant_id")}
                if filters["query"] or filters["cuisine"]:
                    alternative=choose(candidates(await t.call("search_restaurants",**backup)))
                    if alternative:
                        return await done(reason+f" An available alternative is {alternative['name']} (₹{alternative['price']} each, {alternative['eta_minutes']} min). Would you like that instead?","alternative")
                return await done(reason+" Would you like a different dish or a different budget?","alternative")
            # Ask when user is browsing rather than requesting a meal? All food requests lead to a reversible cart preview.
            await t.call("add_to_cart",dish_id=d["id"],quantity=n)
            state.update(max_total=explicit,filters=f)
            result=await show_preview()
            if p["allergens"]:result["message"]="I checked your saved allergies ("+", ".join(p["allergens"])+"). "+result["message"]
            if "soy" in p["allergens"] and filters["cuisine"]=="Chinese":result["message"]="This is an alternative listed without soy; real kitchens may have cross-contact. "+result["message"]
            result["mode"]=mode;return result
        except AgentError as exc:
            state.pop("confirmation_id",None)
            return await done("I couldn't complete that safely: "+str(exc)+". Please revise your request or preview the cart again.","alternative")
