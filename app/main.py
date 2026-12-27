"""HTTP API, authenticated streaming chat, and live tracking."""
import asyncio, json, os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from fastapi import FastAPI, Depends, HTTPException, Request, Header, Query
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import store
from .tools import mcp
from .agent import respond

mcp_app=mcp.streamable_http_app()
@asynccontextmanager
async def lifespan(app):
    store.init()
    async with mcp.session_manager.run():yield

app=FastAPI(title="Twiggy Genie Commerce",version="1.0",lifespan=lifespan)
@app.middleware("http")
async def security_headers(request,call_next):
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["X-Frame-Options"]="DENY"
    if request.url.path not in ("/docs","/redoc"):response.headers["Content-Security-Policy"]="default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'"
    if request.url.path.startswith("/api/"):response.headers.setdefault("Cache-Control","no-store")
    return response
STATIC=Path(__file__).parent/"static"
LOCKS={}
@app.exception_handler(store.RuleError)
async def rule_error(request,exc):return JSONResponse({"detail":str(exc)},status_code=400)

def bearer(authorization: Annotated[str|None,Header()]=None):
    if not authorization or not authorization.lower().startswith("bearer "):raise HTTPException(401,"Bearer token required")
    token=authorization[7:].strip();uid=store.authenticate(token)
    if not uid:raise HTTPException(401,"Invalid or expired bearer token")
    return uid,token
Auth=Annotated[tuple[str,str],Depends(bearer)]

class Signup(BaseModel):
    email: str
    password: str
    profile: dict=Field(default_factory=dict)
class Login(BaseModel):
    email: str
    password: str=Field(max_length=128)
class Add(BaseModel):
    dish_id: str
    quantity: int=Field(1,ge=1,le=99,strict=True)
class Quantity(BaseModel):
    quantity: int=Field(ge=0,le=99,strict=True)
class Confirm(BaseModel):
    confirmation_id: str
class Chat(BaseModel):
    message: str=Field(min_length=1,max_length=2000)

@app.get("/api/health")
def health():return {"status":"ok","restaurants":len(store.RESTAURANTS),"dishes":len(store.DISHES),"mcp":"/mcp"}
@app.post("/api/eval/token")
def eval_token(profile:dict):
    # Required public evaluation bootstrap; production systems would gate this endpoint.
    return store.create_user(profile)
@app.post("/api/auth/signup")
def signup(body:Signup):return store.create_user(body.profile,body.email,body.password)
@app.post("/api/auth/login")
def login(body:Login):return store.login(body.email,body.password)
@app.get("/api/profile")
def profile(auth:Auth):return store.get_profile(auth[0])
@app.patch("/api/profile")
def edit_profile(body:dict,auth:Auth):return store.set_profile(auth[0],body)
@app.get("/api/restaurants")
def restaurants(auth:Auth,query:str|None=None,cuisine:str|None=None,diet:str|None=None,veg:bool|None=None,max_price:Annotated[float|None,Query(gt=0)]=None,min_rating:Annotated[float|None,Query(ge=0,le=5)]=None,max_eta_minutes:Annotated[int|None,Query(gt=0)]=None,min_spice:Annotated[int|None,Query(ge=1,le=5)]=None,max_spice:Annotated[int|None,Query(ge=1,le=5)]=None,exclude_allergens:str|None=None,limit:Annotated[int,Query(ge=1,le=120)]=20,open_only:bool=True):
    return store.search(auth[0],query=query,cuisine=cuisine,diet=diet,veg=veg,max_price=max_price,min_rating=min_rating,max_eta_minutes=max_eta_minutes,min_spice=min_spice,max_spice=max_spice,exclude_allergens=exclude_allergens.split(",") if exclude_allergens else [],limit=limit,open_only=open_only)
@app.get("/api/restaurants/{restaurant_id}/menu")
def menu(restaurant_id:str,auth:Auth):return store.menu(auth[0],restaurant_id)
@app.get("/api/cart")
def cart(auth:Auth):return store.view_cart(auth[0])
@app.post("/api/cart")
def add(body:Add,auth:Auth):return store.edit_cart(auth[0],body.dish_id,body.quantity)
@app.patch("/api/cart/{dish_id}")
def update(dish_id:str,body:Quantity,auth:Auth):return store.edit_cart(auth[0],dish_id,body.quantity,"set")
@app.delete("/api/cart/{dish_id}")
def remove(dish_id:str,auth:Auth):return store.edit_cart(auth[0],dish_id,0,"remove")
@app.post("/api/orders/preview")
def preview(auth:Auth):return store.preview(auth[0])
@app.post("/api/orders")
def place(body:Confirm,auth:Auth):return store.place(auth[0],body.confirmation_id)
@app.get("/api/orders")
def orders(auth:Auth):return store.orders(auth[0])
@app.get("/api/orders/{order_id}")
def track(order_id:str,auth:Auth):return store.get_order(auth[0],order_id)
@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id:str,auth:Auth):return store.cancel(auth[0],order_id)

def sse(event):return "data: "+json.dumps(event,ensure_ascii=False,separators=(",",":"))+"\n\n"
@app.post("/api/chat")
async def chat(body:Chat,auth:Auth):
    uid,token=auth
    async def events():
        queue=asyncio.Queue()
        async def emit(e):await queue.put(e)
        async def worker():
            try:
                async with LOCKS.setdefault(uid,asyncio.Lock()):
                    result=await respond(app,uid,token,body.message,emit)
                raw=result["message"]
                # Word-by-word SSE keeps the conversation readable.
                for piece in raw.split(" "):
                    await emit({"type":"delta","text":piece+" "})
                    await asyncio.sleep(.012)
                # Confirmation IDs stay server side for Genie.
                if result.get("preview"):result["preview"].pop("confirmation_id",None)
                await emit({"type":"result","data":result})
            except Exception:
                await emit({"type":"error","message":"Something went wrong. Your order was not automatically retried; check cart or order history."})
            finally:await queue.put(None)
        task=asyncio.create_task(worker())
        try:
            while True:
                e=await queue.get()
                if e is None:break
                yield sse(e)
        finally:
            if not task.done():task.cancel()
    return StreamingResponse(events(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

@app.get("/api/orders/{order_id}/events")
async def order_events(order_id:str,auth:Auth):
    store.get_order(auth[0],order_id)
    async def events():
        last=None
        while True:
            order=store.get_order(auth[0],order_id)
            if order["status"]!=last:
                yield sse({"type":"order","data":order});last=order["status"]
            if last in ("DELIVERED","CANCELLED"):break
            await asyncio.sleep(1)
    return StreamingResponse(events(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

@app.post("/api/groups")
def new_group(auth:Auth):return store.create_group(auth[0])
@app.delete("/api/groups")
def end_group(auth:Auth):return store.revoke_group(auth[0])
@app.get("/api/groups/{share_token}")
def group_menu(share_token:str):return store.group_menu(share_token)
@app.post("/api/groups/{share_token}/add")
def group_add(share_token:str,body:Add):return store.group_add(share_token,body.dish_id,body.quantity)
@app.get("/group/{share_token}")
def group_page(share_token:str):return FileResponse(STATIC/"group.html")
@app.get("/")
def index():return FileResponse(STATIC/"index.html")
app.mount("/static",StaticFiles(directory=STATIC),name="static")
# Root mount after explicit HTTP API routes so the official SDK owns exactly /mcp.
app.mount("/",mcp_app)
