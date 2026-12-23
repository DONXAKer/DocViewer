class OrderController {
    @PostMapping("/orders")
    public void create() {
        save();
        publish();
    }
    @GetMapping("/orders")
    public void list() {
        jdbcTemplate.query("SELECT * FROM orders");
    }
    public void save() {
        jdbcTemplate.update("INSERT INTO orders VALUES (1, 'new')");
    }
    public void publish() {
        kafkaTemplate.send("order.created", payload);
    }
}
