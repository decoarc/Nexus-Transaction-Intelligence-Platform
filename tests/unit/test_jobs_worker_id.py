import os

from nexus.jobs.worker import make_worker_id


def test_worker_id_shape() -> None:
    wid = make_worker_id()
    _host, pid, suffix = wid.rsplit(":", 2)
    assert pid == str(os.getpid())
    assert len(suffix) == 4
    int(suffix, 16)
    assert len(wid) <= 64
    assert make_worker_id() != wid
