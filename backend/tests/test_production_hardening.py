"""Tests for production hardening (PHASE 15)."""

import pytest

from prism.core.production_hardening import (
    CircuitBreaker,
    FailsafeRecovery,
    IntegrityCheckpoint,
    IntegrityVerifier,
    SLOMonitor,
    SLOTarget,
)


@pytest.fixture
def verifier():
    """Create an integrity verifier."""
    return IntegrityVerifier()


@pytest.fixture
def circuit_breaker():
    """Create a circuit breaker."""
    return CircuitBreaker(failure_threshold=3)


@pytest.fixture
def slo_monitor():
    """Create an SLO monitor."""
    return SLOMonitor()


@pytest.fixture
def recovery():
    """Create a failsafe recovery handler."""
    return FailsafeRecovery()


@pytest.mark.asyncio
async def test_compute_file_hash(verifier):
    """Test computing file hash."""
    content = b"test content"
    hash_value = await verifier.compute_file_hash("test.py", content)

    assert isinstance(hash_value, str)
    assert len(hash_value) == 64  # SHA256


@pytest.mark.asyncio
async def test_create_checkpoint(verifier):
    """Test creating an integrity checkpoint."""
    checkpoint = IntegrityCheckpoint(
        checkpoint_id="cp1",
        component_name="WorkspaceManager",
        file_hashes={"workspaces.py": "abc123"},
        config_hash="xyz789",
    )

    result = await verifier.create_checkpoint(checkpoint)

    assert result is True
    assert len(verifier.checkpoints) == 1


@pytest.mark.asyncio
async def test_verify_checkpoint(verifier):
    """Test verifying a checkpoint."""
    checkpoint = IntegrityCheckpoint(
        checkpoint_id="cp1",
        component_name="TestComponent",
    )

    await verifier.create_checkpoint(checkpoint)
    result = await verifier.verify_checkpoint("cp1")

    assert result["verified"] is True


@pytest.mark.asyncio
async def test_verify_nonexistent_checkpoint(verifier):
    """Test verifying a checkpoint that doesn't exist."""
    result = await verifier.verify_checkpoint("nonexistent")

    assert result["verified"] is False
    assert result["reason"] == "checkpoint_not_found"


@pytest.mark.asyncio
async def test_get_integrity_report(verifier):
    """Test getting integrity report."""
    for i in range(3):
        cp = IntegrityCheckpoint(
            checkpoint_id=f"cp{i}",
            component_name=f"Component{i}",
        )
        await verifier.create_checkpoint(cp)

    report = await verifier.get_integrity_report()

    assert report["total_checkpoints"] == 3
    assert report["components_monitored"] == 3


@pytest.mark.asyncio
async def test_circuit_breaker_success(circuit_breaker):
    """Test circuit breaker with successful calls."""
    async def successful_fn():
        return "success"

    success, result = await circuit_breaker.call_protected(successful_fn)

    assert success is True
    assert result == "success"
    assert circuit_breaker.failure_count == 0


@pytest.mark.asyncio
async def test_circuit_breaker_failure(circuit_breaker):
    """Test circuit breaker with failures."""
    async def failing_fn():
        raise Exception("test error")

    success, result = await circuit_breaker.call_protected(failing_fn)

    assert success is False
    assert circuit_breaker.failure_count == 1
    assert circuit_breaker.is_open is False


@pytest.mark.asyncio
async def test_circuit_breaker_opens_after_threshold(circuit_breaker):
    """Test that circuit breaker opens after failure threshold."""
    async def failing_fn():
        raise Exception("test error")

    # Fail 3 times
    for _ in range(3):
        await circuit_breaker.call_protected(failing_fn)

    assert circuit_breaker.is_open is True


@pytest.mark.asyncio
async def test_circuit_breaker_blocks_when_open(circuit_breaker):
    """Test that circuit breaker blocks calls when open."""
    circuit_breaker.is_open = True

    async def any_fn():
        return "result"

    success, result = await circuit_breaker.call_protected(any_fn)

    assert success is False
    assert "circuit_breaker_open" in str(result)


@pytest.mark.asyncio
async def test_circuit_breaker_reset(circuit_breaker):
    """Test resetting circuit breaker."""
    circuit_breaker.failure_count = 5
    circuit_breaker.is_open = True

    result = await circuit_breaker.reset()

    assert result is True
    assert circuit_breaker.failure_count == 0
    assert circuit_breaker.is_open is False


@pytest.mark.asyncio
async def test_register_slo(slo_monitor):
    """Test registering an SLO target."""
    slo = SLOTarget(
        metric_name="availability",
        target_value=99.9,
        warning_threshold=99.0,
    )

    result = await slo_monitor.register_slo(slo)

    assert result is True
    assert len(slo_monitor.slo_targets) == 1


@pytest.mark.asyncio
async def test_update_metric(slo_monitor):
    """Test updating a metric."""
    slo = SLOTarget(
        metric_name="latency_ms",
        target_value=100.0,
        warning_threshold=150.0,
    )

    await slo_monitor.register_slo(slo)
    result = await slo_monitor.update_metric("latency_ms", 95.0)

    assert result is True
    assert slo_monitor.current_metrics["latency_ms"] == 95.0


@pytest.mark.asyncio
async def test_get_slo_status(slo_monitor):
    """Test getting SLO compliance status."""
    slo1 = SLOTarget("availability", 99.9, 99.0)
    slo2 = SLOTarget("throughput", 1000.0, 800.0)

    await slo_monitor.register_slo(slo1)
    await slo_monitor.register_slo(slo2)

    await slo_monitor.update_metric("availability", 99.95)
    await slo_monitor.update_metric("throughput", 900.0)

    status = await slo_monitor.get_slo_status()

    assert status["total_slos"] == 2
    assert status["compliant"] == 1
    assert status["at_risk"] == 1


@pytest.mark.asyncio
async def test_save_state(recovery):
    """Test saving state."""
    state = {"workspace_id": "w1", "status": "active"}
    result = await recovery.save_state("state1", state)

    assert result is True
    assert "state1" in recovery.last_known_good_state


@pytest.mark.asyncio
async def test_restore_state(recovery):
    """Test restoring state."""
    original_state = {"data": "value"}
    await recovery.save_state("state1", original_state)

    restored = await recovery.restore_state("state1")

    assert restored == original_state


@pytest.mark.asyncio
async def test_restore_nonexistent_state(recovery):
    """Test restoring a state that doesn't exist."""
    result = await recovery.restore_state("nonexistent")

    assert result == {}


@pytest.mark.asyncio
async def test_get_recovery_options(recovery):
    """Test getting recovery options."""
    await recovery.save_state("state1", {"data": "value1"})
    await recovery.save_state("state2", {"data": "value2"})

    options = await recovery.get_recovery_options()

    assert options["available_states"] == 2
    assert options["can_restore"] is True
    assert options["latest_state"] == "state2"


@pytest.mark.asyncio
async def test_circuit_breaker_resets_on_success(circuit_breaker):
    """Test that circuit breaker resets failure count on success."""
    async def failing_fn():
        raise Exception("error")

    async def success_fn():
        return "ok"

    # Fail twice
    for _ in range(2):
        await circuit_breaker.call_protected(failing_fn)

    assert circuit_breaker.failure_count == 2

    # Succeed once
    await circuit_breaker.call_protected(success_fn)

    assert circuit_breaker.failure_count == 0
