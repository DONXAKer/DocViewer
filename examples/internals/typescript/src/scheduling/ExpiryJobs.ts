class ExpiryJobs {
    @Cron("0 * * * *")
    expireUnpaidOrders() {
        metrics.increment("expired");
    }
}
