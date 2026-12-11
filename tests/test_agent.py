from pathlib import Path

from draftvault.agent import Agent
from tests.test_office_com import FakeDoc, FakeProvider


def test_agent_schedules_all_jobs(cfg, vault, clock):
    cfg.com_snapshot_enabled = True
    (Path(cfg.watch_dirs[0]) / "a.pdf").write_bytes(b"pdf")
    agent = Agent(cfg, vault, office=FakeProvider([FakeDoc("Excel", "Book1", "Book1")]), clock=clock)
    res = agent.run_due()
    assert set(res) == {"scan", "com", "retention"}
    assert len(res["scan"]) == 1 and len(res["com"]) == 1
    clock.advance(1)
    assert agent.run_due() == {}  # nothing due yet
    clock.advance(cfg.scan_interval_s)
    assert set(agent.run_due()) == {"scan"}


def test_job_errors_do_not_kill_agent(cfg, vault, clock):
    agent = Agent(cfg, vault, clock=clock)
    agent.jobs[0].fn = lambda: 1 / 0
    agent.run_due()  # logged, not raised
