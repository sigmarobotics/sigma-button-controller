import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "backend"))

from services.offline_route_generator import OfflineRouteGenerator


class _Result:
    """Stand-in for kachaka_api's pb2.Result (success + error_code, never raises)."""

    def __init__(self, success, error_code=0):
        self.success = success
        self.error_code = error_code


def _exec_script(script):
    """Exec a generated script with a stubbed kachaka_api so its helpers can be
    called directly. main() does not run — __name__ is not __main__ here.
    """
    fake = types.ModuleType("kachaka_api")
    fake.KachakaApiClient = lambda addr: types.SimpleNamespace(stub=None, resolver=None)
    fake.pb2 = types.SimpleNamespace(
        GetRequest=lambda **kw: None, Metadata=lambda **kw: None
    )
    saved = sys.modules.get("kachaka_api")
    sys.modules["kachaka_api"] = fake
    try:
        ns = {}
        exec(compile(script, "<gen>", "exec"), ns)
    finally:
        if saved is None:
            sys.modules.pop("kachaka_api", None)
        else:
            sys.modules["kachaka_api"] = saved
    ns["RETRY_DELAY_SEC"] = 0  # don't sleep between attempts in tests
    return ns


def _make_generator():
    return OfflineRouteGenerator()


def _default_script(**overrides):
    kwargs = dict(
        run_id="run-abc-123",
        stops=[
            {"name": "stop_A"},
            {"name": "stop_B", "timeout_sec": 45},
        ],
        shelf_name="shelf_01",
        default_timeout=60,
        pi_url="http://192.168.1.100:8500",
    )
    kwargs.update(overrides)
    return _make_generator().generate(**kwargs)


def test_generate_contains_stops():
    script = _default_script()
    assert "stop_A" in script
    assert "stop_B" in script
    assert "run-abc-123" in script


def test_generate_contains_shelf():
    script = _default_script()
    assert "shelf_01" in script
    assert "move_shelf" in script
    assert "return_shelf" in script


def test_generate_without_shelf_uses_move_to_location():
    script = _default_script(shelf_name="")
    assert "SHELF_NAME = ''" in script
    assert "client.move_to_location(stop_name)" in script
    compile(script, "<test>", "exec")


def test_generate_contains_imu_thresholds():
    script = _default_script()
    assert "GZ_MIN_PEAK = 0.2" in script
    assert "WINDOW_SAMPLES = 15" in script
    assert "ZC_THRESHOLD = 2" in script


def test_generate_contains_report_url():
    script = _default_script()
    assert "http://192.168.1.100:8500" in script
    assert "/api/routes/offline/report" in script


def test_generate_contains_grpc_internal():
    script = _default_script()
    assert "100.94.1.1:26400" in script


def test_generate_per_stop_timeout_override():
    script = _default_script()
    # stop_B has timeout_sec=45
    assert "45" in script


def test_generate_is_valid_python():
    script = _default_script()
    compile(script, "<test>", "exec")  # must not raise


def test_generate_default_offline_settings():
    script = _default_script()
    assert "RETURN_RETRIES = 2" in script
    assert "RESET_SHELF_BEFORE_MOVE = False" in script


def test_generate_custom_return_retry_limit():
    script = _default_script(return_retries=5)
    assert "RETURN_RETRIES = 5" in script
    compile(script, "<test>", "exec")


def test_generate_zero_retries_still_valid():
    script = _default_script(return_retries=0)
    assert "RETURN_RETRIES = 0" in script
    compile(script, "<test>", "exec")


def test_reset_shelf_pose_resolves_id_not_name():
    """reset_shelf_pose takes a shelf ID and skips the resolver, unlike move_shelf."""
    script = _default_script(reset_shelf_before_move=True)
    assert "RESET_SHELF_BEFORE_MOVE = True" in script
    assert "resolve_shelf_id_or_name(SHELF_NAME)" in script
    assert "client.reset_shelf_pose(shelf_id)" in script
    compile(script, "<test>", "exec")


def test_retry_helper_inspects_result_success():
    """kachaka_api returns Result(success=False) rather than raising, so a retry
    loop that only catches exceptions would never fire."""
    script = _default_script()
    assert 'getattr(result, "success", False)' in script
    assert "time.sleep(RETRY_DELAY_SEC)" in script


def test_finishing_steps_use_retry_and_report_failure():
    script = _default_script()
    assert "lambda: client.return_shelf(SHELF_NAME), RETURN_RETRIES" in script
    assert '_run_command("return_home", lambda: client.return_home(), RETURN_RETRIES)' in script
    # a shelf left behind must not be reported as a clean completion
    assert "if returned and homed:" in script


def test_run_command_retries_until_success():
    ns = _exec_script(_default_script())
    calls = []

    def flaky():
        calls.append(1)
        return _Result(len(calls) >= 3)

    assert ns["_run_command"]("flaky", flaky, retries=3) is True
    assert len(calls) == 3


def test_run_command_gives_up_after_limit():
    ns = _exec_script(_default_script())
    calls = []

    def always_fail():
        calls.append(1)
        return _Result(False, error_code=7)

    assert ns["_run_command"]("bad", always_fail, retries=2) is False
    assert len(calls) == 3  # 1 initial attempt + 2 retries


def test_run_command_retries_transport_exceptions():
    """Transport errors raise; command rejections don't. Both must retry."""
    ns = _exec_script(_default_script())
    calls = []

    def raiser():
        calls.append(1)
        if len(calls) < 2:
            raise RuntimeError("grpc unavailable")
        return _Result(True)

    assert ns["_run_command"]("t", raiser, retries=2) is True
    assert len(calls) == 2


def test_run_command_zero_retries_attempts_once():
    ns = _exec_script(_default_script())
    calls = []

    def fail():
        calls.append(1)
        return _Result(False)

    assert ns["_run_command"]("z", fail, retries=0) is False
    assert len(calls) == 1


def test_run_command_treats_missing_success_attr_as_failure():
    """A None return (or anything without .success) must not count as success."""
    ns = _exec_script(_default_script())
    assert ns["_run_command"]("none", lambda: None, retries=0) is False


def test_shelfless_route_skips_reset_and_shelf_return():
    script = _default_script(shelf_name="", reset_shelf_before_move=True)
    assert "SHELF_NAME = ''" in script
    # both guarded by SHELF_NAME, so an empty shelf name disables them at runtime
    assert "if SHELF_NAME and RESET_SHELF_BEFORE_MOVE:" in script
    compile(script, "<test>", "exec")
