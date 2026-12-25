"""Supply offline capacity samples through the same store API as the rotation matrix."""


def sample_capacity(store, now=None, *, carbon=500, neon=500, pro=500):
    limits = {"pg-gemini-4-carbon": carbon, "pg-gemini-4-neon": neon, "pg-gemini-3.1-pro-preview": pro}
    store.save_matrix_snapshots({
        bid: dict(limit=n, remaining=n, effective_remaining=n, settled_effective_remaining=n,
                  available_accounts=int(n > 0))
        for bid, n in limits.items()
    }, now=now)
