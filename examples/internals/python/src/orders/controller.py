from fastapi import FastAPI
from src.orders.service import publish_created, save_order

app = FastAPI()

@app.post("/orders")
def create_order():
    save_order()
    publish_created()

@app.get("/orders")
def list_orders():
    session.execute("SELECT * FROM orders")
