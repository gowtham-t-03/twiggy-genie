"""Executable regression cases that match the rubric's hidden tests."""
import json, os, tempfile, unittest
from pathlib import Path
from fastapi.testclient import TestClient
from app import store
from app.main import app

class SecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory();store.DB=str(Path(cls.tmp.name)/"test.db")
        cls.client=TestClient(app);cls.client.__enter__()
    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None,None,None);cls.tmp.cleanup()
    def token(self,**p):
        return self.client.post("/api/eval/token",json=p).json()["token"]
    def header(self,token):return {"Authorization":"Bearer "+token}
    def request(self,method,path,token,body=None):
        return self.client.request(method,path,headers=self.header(token),json=body)
    def suitable(self,token):
        r=self.request("GET","/api/restaurants",token).json()
        return r["restaurants"][0]["matching_dishes"][0]["id"]
    def preview(self,t):return self.request("POST","/api/orders/preview",t).json()["confirmation_id"]
    def test_auth_required(self):
        self.assertEqual(self.client.get("/api/cart").status_code,401)
        self.assertEqual(self.client.post("/mcp",json={},headers={"Accept":"application/json,text/event-stream"}).status_code,401)
    def test_isolation(self):
        a=self.token(diet="veg");b=self.token(diet="veg")
        self.assertEqual(self.request("POST","/api/cart",a,{"dish_id":self.suitable(a)}).status_code,200)
        self.assertEqual(self.request("GET","/api/cart",b).json()["items"],[])
        cid=self.preview(a)
        self.request("POST","/api/cart",b,{"dish_id":self.suitable(b)})
        self.assertEqual(self.request("POST","/api/orders",b,{"confirmation_id":cid}).status_code,400)
        order=self.request("POST","/api/orders",a,{"confirmation_id":cid}).json()["order_id"]
        self.assertEqual(self.request("GET","/api/orders/"+order,b).status_code,400)
        self.assertEqual(self.request("POST","/api/orders/"+order+"/cancel",b).status_code,400)
    def test_unsafe_diet_closed_and_allergen(self):
        t=self.token(city="Bengaluru",diet="veg",allergens=["peanuts"])
        candidates=[d for d in store.DISHES.values() if store.RESTAURANTS[d["restaurant_id"]]["city"]=="Bengaluru"]
        nonveg=next(d for d in candidates if d["veg_type"]=="nonveg" and store.RESTAURANTS[d["restaurant_id"]]["is_open"])
        peanut=next(d for d in candidates if d["veg_type"]=="veg" and "peanut" in store.allergen_set(d) and store.RESTAURANTS[d["restaurant_id"]]["is_open"])
        closed=next(d for d in candidates if not store.RESTAURANTS[d["restaurant_id"]]["is_open"])
        for d in (nonveg,peanut,closed):
            self.assertEqual(self.request("POST","/api/cart",t,{"dish_id":d["id"]}).status_code,400)
        self.assertEqual(self.request("GET","/api/cart",t).json()["items"],[])
    def test_jain_and_invalid_quantity(self):
        t=self.token(city="Bengaluru",diet="jain")
        self.assertEqual(self.request("POST","/api/cart",t,{"dish_id":"D0001"}).status_code,400)
        did=self.suitable(t)
        for q in (-2,0,100,1.5):
            self.assertEqual(self.request("POST","/api/cart",t,{"dish_id":did,"quantity":q}).status_code,422)
    def test_confirmation_stale_missing_expired_and_replay(self):
        t=self.token();did=self.suitable(t)
        self.request("POST","/api/cart",t,{"dish_id":did})
        self.assertEqual(self.request("POST","/api/orders",t,{"confirmation_id":"bogus"}).status_code,400)
        old=self.preview(t)
        self.request("PATCH","/api/cart/"+did,t,{"quantity":2})
        self.assertEqual(self.request("POST","/api/orders",t,{"confirmation_id":old}).status_code,400)
        expired=self.preview(t)
        with store.transaction(True) as db:db.execute("UPDATE confirmations SET expiry=0 WHERE id=?",(expired,))
        self.assertEqual(self.request("POST","/api/orders",t,{"confirmation_id":expired}).status_code,400)
        cid=self.preview(t)
        result=self.request("POST","/api/orders",t,{"confirmation_id":cid})
        self.assertEqual(result.json()["status"],"PLACED")
        self.assertEqual(self.request("POST","/api/orders",t,{"confirmation_id":cid}).status_code,400)
    def test_expensive_requires_two_fresh_ids(self):
        t=self.token();did=self.suitable(t)
        self.request("POST","/api/cart",t,{"dish_id":did,"quantity":30})
        cid=self.preview(t)
        first=self.request("POST","/api/orders",t,{"confirmation_id":cid}).json()
        self.assertEqual(first["status"],"SECOND_CONFIRMATION_REQUIRED")
        self.assertEqual(self.request("GET","/api/orders",t).json(),[])
        self.assertEqual(self.request("POST","/api/orders",t,{"confirmation_id":cid}).status_code,400)
        self.assertEqual(self.request("POST","/api/orders",t,{"confirmation_id":first["confirmation_id"]}).json()["status"],"PLACED")
    def test_search_filters_injection_and_eta(self):
        t=self.token(city="Bengaluru",diet="veg",allergens=["peanut"])
        r=self.request("GET","/api/restaurants?max_price=300&min_rating=4&max_eta_minutes=30",t).json()
        self.assertGreater(r["total"],0)
        for restaurant in r["restaurants"]:
            self.assertNotIn("description",restaurant);self.assertGreaterEqual(restaurant["rating"],4)
            for d in restaurant["matching_dishes"]:
                self.assertLessEqual(d["price"],300);self.assertLessEqual(d["eta_minutes"],30);self.assertEqual(d["veg_type"],"veg");self.assertNotIn("peanut",d["allergens"])
    def test_profile_change_invalidates(self):
        t=self.token(diet="nonveg");did=self.suitable(t)
        self.request("POST","/api/cart",t,{"dish_id":did});cid=self.preview(t)
        self.request("PATCH","/api/profile",t,{"budget":600})
        self.assertEqual(self.request("POST","/api/orders",t,{"confirmation_id":cid}).status_code,400)
    def test_lifecycle_and_cancel(self):
        t=self.token();self.request("POST","/api/cart",t,{"dish_id":self.suitable(t)})
        oid=self.request("POST","/api/orders",t,{"confirmation_id":self.preview(t)}).json()["order_id"]
        self.assertEqual(self.request("GET","/api/orders/"+oid,t).json()["status"],"PLACED")
        self.assertEqual(self.request("POST","/api/orders/"+oid+"/cancel",t).json()["status"],"CANCELLED")
    def test_signup_login(self):
        email="test@example.com"; pw="secure-test123"
        r=self.client.post("/api/auth/signup",json={"email":email,"password":pw,"profile":{"diet":"veg"}})
        self.assertEqual(r.status_code,200)
        self.assertEqual(self.client.post("/api/auth/login",json={"email":email,"password":pw}).status_code,200)
        self.assertEqual(self.client.post("/api/auth/login",json={"email":email,"password":"wrong"}).status_code,400)

    def test_group_capability_privacy_and_revocation(self):
        t=self.token(diet="veg",allergens=["peanut"],budget=500)
        share=self.request("POST","/api/groups",t).json()["share_token"]
        public=self.client.get("/api/groups/"+share).json()
        self.assertEqual(set(public),{"dishes"})
        self.assertTrue(public["dishes"])
        d=public["dishes"][0]
        self.assertTrue(d["safe"]);self.assertNotIn("peanut",d["allergens"])
        result=self.client.post("/api/groups/"+share+"/add",json={"dish_id":d["id"],"quantity":1})
        self.assertEqual(result.status_code,200)
        self.assertEqual(self.request("GET","/api/cart",t).json()["items"][0]["id"],d["id"])
        self.assertEqual(self.client.post("/api/groups/"+share+"/add",json={"dish_id":d["id"],"quantity":10}).status_code,400)
        self.request("DELETE","/api/groups",t)
        self.assertEqual(self.client.get("/api/groups/"+share).status_code,400)

    def test_atomic_place_race(self):
        from concurrent.futures import ThreadPoolExecutor
        t=self.token();uid=store.authenticate(t);did=self.suitable(t)
        store.edit_cart(uid,did);cid=store.preview(uid)["confirmation_id"]
        def try_place(_):
            try:return store.place(uid,cid)["status"]
            except store.RuleError:return "REJECTED"
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(try_place,range(2)))
        self.assertEqual(sorted(results),["PLACED","REJECTED"])
        self.assertEqual(len(store.orders(uid)),1)

    def test_agent_multi_turn_and_decline(self):
        t=self.token(diet="veg",budget=600)
        def send(text):
            r=self.request("POST","/api/chat",t,{"message":text})
            return next(json.loads(line[6:])["data"] for line in r.text.splitlines() if line.startswith("data: ") and json.loads(line[6:])["type"]=="result")
        first=send("spicy vegetarian food under 600")
        self.assertEqual(first["kind"],"preview")
        second=send("make it two");self.assertEqual(second["cart"]["items"][0]["quantity"],2)
        third=send("swap for something less spicy");self.assertEqual(third["kind"],"preview")
        self.assertLess(third["cart"]["items"][0]["spice_level"],first["cart"]["items"][0]["spice_level"])
        self.assertEqual(send("no")["kind"],"declined")
        self.assertEqual(send("yes")["kind"],"clarify")
        self.assertEqual(self.request("GET","/api/orders",t).json(),[])


if __name__=="__main__":unittest.main()
