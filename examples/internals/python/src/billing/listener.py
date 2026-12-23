from src.orders.service import save_order

@consumer.subscribe("payment.completed")
def payment_completed():
    save_order()
    cache.set("order:1", "paid")
