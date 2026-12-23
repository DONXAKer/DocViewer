class PaymentListener {
    @EventPattern("payment.completed")
    accept() {
        this.update();
    }
    update() {
        database.query("UPDATE orders SET status = 'paid'");
        cache.set("order:1", "paid");
    }
}
