"""Limpieza: sesiones inactivas que caducan y temporales huérfanos de un arranque anterior."""

import os
import time

from silent_download import web


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_idle_session_expires_and_its_files_are_removed(tmp_path):
    clock = Clock()
    sessions = web.Sessions(clock=clock, ttl=600)
    sid, state = sessions.get(None)
    root = tmp_path / "job"
    (root / "0").mkdir(parents=True)
    (root / "0" / "a.mp3").write_bytes(b"x")
    state.root = root
    clock.now += 601
    other, _ = sessions.get(None)  # otra persona llega: se barren las caducadas
    assert sid not in sessions._by_id and other in sessions._by_id
    assert not root.exists()
    new_sid, _ = sessions.get(sid)  # la cookie vieja recibe una sesión nueva, nunca el mismo id
    assert new_sid != sid


def test_active_session_does_not_expire_while_it_keeps_polling(tmp_path):
    clock = Clock()
    sessions = web.Sessions(clock=clock, ttl=600)
    sid, state = sessions.get(None)
    state.root = tmp_path
    for _ in range(5):
        clock.now += 500
        assert sessions.get(sid)[1] is state  # cada sondeo renueva la actividad
    assert tmp_path.exists()


def test_session_with_a_running_download_is_never_expired(tmp_path):
    clock = Clock()
    sessions = web.Sessions(clock=clock, ttl=600)
    sid, state = sessions.get(None)
    state.state = "running"
    state.root = tmp_path
    clock.now += 10_000
    sessions.get(None)
    assert sid in sessions._by_id and tmp_path.exists()


def test_stale_temp_dirs_are_removed_but_recent_and_foreign_ones_stay(tmp_path):
    old, recent, foreign = tmp_path / "silent-download-old", tmp_path / "silent-download-new", tmp_path / "otra-cosa"
    for d in (old, recent, foreign):
        d.mkdir()
        (d / "f").write_bytes(b"x")
    past = time.time() - 7200
    os.utime(old, (past, past))
    os.utime(foreign, (past, past))
    assert web.clean_stale_temp(max_age=3600, base=tmp_path) == 1
    assert not old.exists() and recent.exists() and foreign.exists()


def test_stale_temp_cleanup_does_not_follow_symlinks(tmp_path):
    target = tmp_path / "importante"
    target.mkdir()
    (target / "dato").write_bytes(b"x")
    link = tmp_path / "silent-download-link"
    link.symlink_to(target, target_is_directory=True)
    past = time.time() - 7200
    os.utime(target, (past, past))
    assert web.clean_stale_temp(max_age=3600, base=tmp_path) == 0
    assert (target / "dato").exists()
