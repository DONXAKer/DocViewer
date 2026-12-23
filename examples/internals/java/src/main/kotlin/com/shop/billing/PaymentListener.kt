class PaymentListener {
    @KafkaListener(topics = ["payment.completed"])
    fun accept() {
        update()
    }
    fun update() {
        jdbcTemplate.update("UPDATE orders SET status = 'paid'")
        redisTemplate.opsForValue().set("order:1", "paid")
    }
}
