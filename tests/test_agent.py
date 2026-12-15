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


def test_file_that_loses_its_backup_is_captured_again(cfg, vault, clock):
    """If retention removes a file's only backup, the next scan must back it up again
    even though the file itself hasn't changed."""
    f = Path(cfg.watch_dirs[0]) / "budget.xlsx"
    f.write_bytes(b"numbers")
    cfg.keep_latest = False
    cfg.max_age_days = 1
    agent = Agent(cfg, vault, clock=clock)
    assert len(agent._scan()) == 1
    clock.advance(2 * 86400)
    rep = agent.prune()
    assert rep.aged_out == 1 and vault.versions_for(str(f)) == []
    assert len(agent._scan()) == 1
    assert len(vault.versions_for(str(f))) == 1


def test_undersized_cap_keeps_current_files_backed_up(cfg, vault, clock, caplog):
    import logging
    import os
    folder = Path(cfg.watch_dirs[0])
    for name in ("a.xlsx", "b.docx", "c.pdf"):
        (folder / name).write_bytes(os.urandom(30_000))
    cfg.max_total_bytes = 10_000
    agent = Agent(cfg, vault, clock=clock)
    assert len(agent._scan()) == 3
    with caplog.at_level(logging.WARNING):
        rep = agent.prune()
    assert rep.cap_unmet and rep.evicted_for_size == 0
    for name in ("a.xlsx", "b.docx", "c.pdf"):
        assert len(vault.versions_for(str(folder / name))) == 1
    assert agent._scan() == []  # nothing lost, nothing to recapture
