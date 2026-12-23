def save_order():
    session.execute("INSERT INTO orders VALUES (1, 'new')")

def publish_created():
    producer.send("order.created", {})
