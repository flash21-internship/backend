from concurrent.futures import ThreadPoolExecutor

import pytest

from app.login_limits import LoginLimited, LoginLimits, PER_PEER, PER_USERNAME, TOTAL


def test_peer_and_global_limits():
    limits = LoginLimits(lambda: 0)
    for i in range(PER_PEER):
        limits.reserve(str(i), "peer")
    with pytest.raises(LoginLimited):
        limits.reserve("other", "peer")
    for i in range(PER_PEER, TOTAL):
        limits.reserve(str(i), str(i))
    with pytest.raises(LoginLimited):
        limits.reserve("other", "new")


def test_reservation_is_atomic():
    limits = LoginLimits(lambda: 0)

    def reserve(index):
        try:
            return limits.reserve("user", str(index))
        except LoginLimited:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = [item for item in pool.map(reserve, range(20)) if item]
    assert len(accepted) == PER_USERNAME
    limits.release(accepted[0])
    assert reserve(21) is not None
