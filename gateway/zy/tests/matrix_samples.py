"""Offline fixtures for the authoritative TW gate and rotation matrix."""
import asyncio

from gateway.zy import mihomo_mgr


async def verify_tw_egress(store):
    """Stand in for a successful controller probe using the real per-store publisher."""
    state = mihomo_mgr.sticky_state(store)
    keywords = store.get_setting("mihomo_region_allow_keywords", "TW|台湾")
    assert state.verified("TW Fixed 1", keywords, state.config_stamp())
    assert not mihomo_mgr.forwarding_blocked(store)


def allow_tw_egress(store):
    asyncio.run(verify_tw_egress(store))


def sample_capacity(store, now=None, *, carbon=500, neon=500, helium=500, accounts=50):
    # Default to a well-provisioned Ultra pool, including near PT midnight.
    limits = {"pg-gemini-4-carbon": carbon, "pg-gemini-4-neon": neon, "pg-gemini-helium": helium}
    store.save_matrix_snapshots({
        bid: dict(limit=n, remaining=n, effective_remaining=n, settled_effective_remaining=n,
                  available_accounts=accounts if n else 0, available_ultra_accounts=accounts if n else 0)
        for bid, n in limits.items()
    }, now=now, shared_paid_non4c_lanes=2 * accounts if neon or helium else 0, free_helium_lanes=0)
