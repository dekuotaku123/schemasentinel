from app.sandbox.docker_backend import build_run_command, docker_available


def test_docker_command_is_locked_down():
    cmd = build_run_command("ss_pg_test", 54321, "pw")
    j = " ".join(cmd)
    assert cmd[:2] == ["docker", "run"] and "--rm" in cmd
    assert "--cap-drop ALL" in j and "no-new-privileges" in j and "--read-only" in cmd
    assert "--memory " in j and "--cpus " in j and "--pids-limit" in j
    assert "127.0.0.1:54321:5432" in j
    assert "-v" not in cmd and "--volume" not in cmd and "--mount" not in cmd  # no host mounts
    assert "docker.sock" not in j and "--privileged" not in cmd and "--network host" not in j


def test_docker_unavailability_is_reported_not_raised():
    ok, why = docker_available()
    assert isinstance(ok, bool) and isinstance(why, str)
