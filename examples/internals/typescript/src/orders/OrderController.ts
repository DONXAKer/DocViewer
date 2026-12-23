class OrderController {
    @Post("/orders")
    create() {
        this.save();
        this.publish();
    }
    @Get("/orders")
    list() {
        database.query("SELECT * FROM orders");
    }
    save() {
        database.query("INSERT INTO orders VALUES (1, 'new')");
    }
    publish() {
        producer.send({ topic: "order.created", messages: [] });
    }
}
