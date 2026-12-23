class ExpiryJobs {
    @Scheduled(fixedRate = 60000)
    public void expireUnpaidOrders() {
        metrics.increment("expired");
    }
}
