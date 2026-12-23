@app.on_event("startup")
@repeat_every(seconds=60)
def expire_unpaid_orders():
    return None
