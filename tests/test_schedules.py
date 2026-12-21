from pathlib import Path

import pytest

from app.catalog import catalog, merge, unpack
from scanner.__main__ import run
from scanner.code import extract


@pytest.mark.parametrize(
    "filename, code, name, interval",
    [
        (
            "Jobs.java",
            '@Scheduled(cron = "0 0 1 * * ?", zone="Europe/Moscow") public void clear() {}',
            "clear",
            "0 0 1 * * ?",
        ),
        (
            "Jobs.kt",
            "@Scheduled(fixedDelay = 5, timeUnit = TimeUnit.MINUTES) fun retry() {}",
            "retry",
            "5 minutes",
        ),
        (
            "jobs.py",
            "@scheduler.scheduled_job('interval', minutes=10)\ndef poll(): pass",
            "poll",
            "minutes=10",
        ),
        ("jobs.ts", "@Cron('0 * * * *') async sync() {}", "sync", "0 * * * *"),
        ("jobs.js", "cron.schedule('*/5 * * * *', refresh)", "refresh", "*/5 * * * *"),
    ],
)
def test_scheduled_methods(filename, code, name, interval):
    jobs = [f for f in extract(Path(filename), code) if f["kind"] == "schedule"]
    assert len(jobs) == 1
    assert jobs[0]["name"] == name
    assert interval in jobs[0]["schedule"]
    assert filename in jobs[0]["source"]


def test_schedules_in_snapshot_and_zip(tmp_path, monkeypatch):
    root = tmp_path / "example"
    root.mkdir()
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    (root / "Jobs.java").write_text("""
    @RestController @RequestMapping("/api")
    class Jobs {
        @GetMapping("/items") public List list() { }
        @Scheduled(fixedDelayString = "${job.delay:5000}")
        @Transactional
        public void refresh() { }
        // @Scheduled(cron = "0 0 0 * * ?") void obsolete() {}
    }
    """)
    props = root / "application.properties"
    args = [str(root), "--no-ai", "--incremental", "--non-interactive"]
    first = run(args)
    assert "5000" in first["nodes"][0]["schedules"][0]["schedule"]
    props.write_text("job.delay=9000")
    result = run(args)
    (service,) = result["nodes"]
    assert service["endpoints"] == ["GET /api/items"]
    (job,) = service["schedules"]
    assert job["name"] == "refresh" and "9000" in job["schedule"]
    archive = (root / "docviewer-output/viewer-import.zip").read_bytes()
    restored = catalog(merge({}, unpack([("input.zip", archive)])))
    assert restored["nodes"] == result["nodes"]
