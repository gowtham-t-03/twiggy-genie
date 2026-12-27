"""Actual network MCP connection using the official SDK; point it at your deployed URL."""
import argparse, asyncio, json
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
async def main(url):
    async with httpx.AsyncClient(base_url=url,trust_env=False) as h:
        response=await h.post("/api/eval/token",json={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500});response.raise_for_status();token=response.json()["token"]
    async with httpx.AsyncClient(headers={"Authorization":"Bearer "+token},timeout=30,trust_env=False) as h:
        async with streamable_http_client(url.rstrip("/")+"/mcp",http_client=h,terminate_on_close=False) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                tools=(await session.list_tools()).tools
                print("MCP tools:",[t.name for t in tools])
                assert all(t.inputSchema and t.outputSchema for t in tools)
                async def call(name,args={}):
                    r=await session.call_tool(name,args)
                    if r.isError:raise RuntimeError(r.content)
                    return r.structuredContent
                found=await call("search_restaurants",{"max_price":300,"max_eta_minutes":30,"min_spice":4})
                dish=found["restaurants"][0]["matching_dishes"][0]
                await call("get_menu",{"restaurant_id":dish["restaurant_id"]})
                await call("add_to_cart",{"dish_id":dish["id"],"quantity":1})
                preview=await call("preview_order")
                print("Preview:",dish["name"],"INR",preview["total"],"ETA",preview["eta_minutes"])
                rejected=await session.call_tool("place_order",{"confirmation_id":"invalid-confirmation-id"})
                assert rejected.isError
                placed=await call("place_order",{"confirmation_id":preview["confirmation_id"]})
                tracked=await call("track_order",{"order_id":placed["order_id"]})
                print("Order:",tracked["order_id"],tracked["status"])
                await call("cancel_order",{"order_id":placed["order_id"]})
                print("PASS: remote MCP auth, discovery, typed schemas, search, menu, cart, preview, reject invalid confirmation, place, track, cancel.")
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("url",nargs="?",default="http://localhost:8000");asyncio.run(main(p.parse_args().url))
