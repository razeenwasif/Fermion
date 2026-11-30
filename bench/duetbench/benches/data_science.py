"""Data science prototyping & R&D (non-LLM): NumPy/BLAS, pandas, Polars, scikit-learn, SciPy, XGBoost."""
from __future__ import annotations

from ..core import Context, Skip, bench, measure, need_module


@bench("ds.numpy", "NumPy: matmul GFLOPS, SVD, eigh, FFT, sort", modules=["numpy"])
def numpy_bench(ctx: Context) -> None:
    import numpy as np
    rng = np.random.default_rng(0)
    n = ctx.size(4096, 1024)
    for dtype, tag in ((np.float32, "f32"), (np.float64, "f64")):
        a, b = rng.random((n, n), dtype=dtype), rng.random((n, n), dtype=dtype)
        st = measure(lambda: a @ b, repeats=ctx.repeats)
        ctx.record(f"matmul_{tag}_n{n}", 2 * n**3 / st.median / 1e9, "GFLOPS", higher=True)
    m = rng.random((ctx.size(2000, 600),) * 2)
    ctx.record_time("svd", measure(lambda: np.linalg.svd(m, full_matrices=False), repeats=ctx.size(3, 2)))
    sym = m + m.T
    ctx.record_time("eigh", measure(lambda: np.linalg.eigh(sym), repeats=ctx.size(3, 2)))
    sig = rng.random(2 ** ctx.size(24, 20))
    ctx.record_time("fft_real", measure(lambda: np.fft.rfft(sig), repeats=ctx.repeats))
    arr = rng.random(ctx.size(50_000_000, 5_000_000))
    ctx.record_time("sort", measure(lambda: np.sort(arr), repeats=ctx.size(3, 2)))
    try:
        ctx.note("blas", np.show_config(mode="dicts")["Build Dependencies"]["blas"]["name"])
    except Exception:
        pass


def _frame(ctx: Context):
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(1)
    n = ctx.size(10_000_000, 1_000_000)
    df = pd.DataFrame({
        "user": rng.integers(0, 1_000_000, n),
        "cat": pd.Categorical(rng.choice(["alpha", "beta", "gamma", "delta", "eps"], n)),
        "amount": rng.gamma(2.0, 30.0, n),
        "ts": pd.date_range("2025-01-01", periods=n, freq="s"),
        "note": rng.choice(["ok", "refund requested", "fraud check", "late delivery", "gift"], n),
    })
    dim = pd.DataFrame({"user": np.arange(1_000_000), "segment": rng.integers(0, 20, 1_000_000)})
    return df, dim


@bench("ds.pandas", "pandas ETL: groupby, join, sort, string ops, rolling, CSV/Parquet IO", modules=["pandas", "numpy"])
def pandas_bench(ctx: Context) -> None:
    df, dim = _frame(ctx)
    reps = ctx.size(3, 2)
    ctx.record_time("groupby_agg", measure(lambda: df.groupby(["cat", "user"], observed=True)["amount"].agg(["sum", "mean", "count"]), repeats=reps))
    ctx.record_time("merge", measure(lambda: df.merge(dim, on="user", how="left"), repeats=reps))
    ctx.record_time("sort_values", measure(lambda: df.sort_values(["cat", "amount"]), repeats=reps))
    ctx.record_time("str_contains", measure(lambda: df["note"].str.contains("refund|fraud", regex=True), repeats=reps))
    ctx.record_time("rolling_mean", measure(lambda: df["amount"].rolling(1000).mean(), repeats=reps))
    d = ctx.tmp()
    small = df.head(ctx.size(3_000_000, 300_000))
    ctx.record_time("csv_write", measure(lambda: small.to_csv(d / "x.csv", index=False), repeats=1, warmup=0))
    ctx.record_time("csv_read", measure(lambda: __import__("pandas").read_csv(d / "x.csv"), repeats=2, warmup=0))
    try:
        need_module("pyarrow")
        ctx.record_time("parquet_write", measure(lambda: df.to_parquet(d / "x.parquet"), repeats=2, warmup=0))
        ctx.record_time("parquet_read", measure(lambda: __import__("pandas").read_parquet(d / "x.parquet"), repeats=reps))
    except Skip:
        ctx.log("pyarrow missing: parquet skipped")


@bench("ds.polars", "Polars lazy ETL: same queries as pandas", modules=["polars", "numpy"])
def polars_bench(ctx: Context) -> None:
    import polars as pl
    df_pd, dim_pd = _frame(ctx)
    df, dim = pl.from_pandas(df_pd), pl.from_pandas(dim_pd)
    reps = ctx.size(3, 2)
    ctx.record_time("groupby_agg", measure(lambda: df.lazy().group_by(["cat", "user"]).agg(
        pl.col("amount").sum().alias("s"), pl.col("amount").mean().alias("m"), pl.len()).collect(), repeats=reps))
    ctx.record_time("merge", measure(lambda: df.join(dim, on="user", how="left"), repeats=reps))
    ctx.record_time("sort_values", measure(lambda: df.sort(["cat", "amount"]), repeats=reps))
    ctx.record_time("str_contains", measure(lambda: df.select(pl.col("note").str.contains("refund|fraud")), repeats=reps))
    ctx.record_time("rolling_mean", measure(lambda: df.select(pl.col("amount").rolling_mean(1000)), repeats=reps))
    d = ctx.tmp()
    ctx.record_time("parquet_write", measure(lambda: df.write_parquet(d / "x.parquet"), repeats=2, warmup=0))
    ctx.record_time("parquet_read", measure(lambda: pl.read_parquet(d / "x.parquet"), repeats=reps))


@bench("ds.sklearn", "scikit-learn: random forest, gradient boosting, k-means, logistic regression, PCA", modules=["sklearn", "numpy"])
def sklearn_bench(ctx: Context) -> None:
    import numpy as np
    from sklearn.cluster import KMeans
    from sklearn.datasets import make_classification
    from sklearn.decomposition import PCA
    from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
    from sklearn.linear_model import LogisticRegression

    X, y = make_classification(n_samples=ctx.size(300_000, 30_000), n_features=50, n_informative=20, random_state=0)
    X = X.astype(np.float32)
    reps = ctx.size(2, 1)
    ctx.record_time("random_forest_fit", measure(lambda: RandomForestClassifier(n_estimators=100, n_jobs=-1, random_state=0).fit(X, y),
                                                 repeats=reps, warmup=0))
    ctx.record_time("hist_gbdt_fit", measure(lambda: HistGradientBoostingClassifier(max_iter=200, random_state=0).fit(X, y),
                                             repeats=reps, warmup=0))
    ctx.record_time("logreg_fit", measure(lambda: LogisticRegression(max_iter=300).fit(X, y), repeats=reps, warmup=0))
    big = np.random.default_rng(0).random((ctx.size(1_000_000, 100_000), 20), dtype=np.float32)
    ctx.record_time("kmeans_k16", measure(lambda: KMeans(16, n_init=1, max_iter=50, random_state=0).fit(big), repeats=reps, warmup=0))
    ctx.record_time("pca_10", measure(lambda: PCA(10, random_state=0).fit(big), repeats=reps, warmup=0))


@bench("ds.scipy", "SciPy: sparse LP (HiGHS), sparse Poisson solve, stiff ODE", modules=["scipy", "numpy"])
def scipy_bench(ctx: Context) -> None:
    import numpy as np
    from scipy import sparse
    from scipy.integrate import solve_ivp
    from scipy.optimize import linprog
    from scipy.sparse.linalg import spsolve

    rng = np.random.default_rng(0)
    # HiGHS time grows steeply with size (M2 Pro: 3k → 4 s, 5k → 44 s, 8k → 101 s; 20k took ~29 min on the M6),
    # so full mode stops at 4k with ~10 non-zeros per row.
    m = n = ctx.size(4_000, 1_500)
    A = sparse.random(m, n, density=10 / n, random_state=0, format="csr") + sparse.eye(m, n, format="csr")
    x0 = rng.random(n)
    b = A @ x0 * 0.9
    c = rng.random(n) + 0.1
    def lp():
        res = linprog(c, A_ub=-A, b_ub=-b, bounds=(0, None), method="highs")
        assert res.status == 0, res.message
    ctx.record_time(f"linprog_highs_n{n}", measure(lp, repeats=ctx.size(3, 2), warmup=0))

    k = ctx.size(700, 200)
    T = sparse.diags([-1.0, 2.0, -1.0], [-1, 0, 1], shape=(k, k))
    L = (sparse.kron(sparse.eye(k), T) + sparse.kron(T, sparse.eye(k))).tocsc()
    rhs = np.ones(k * k)
    ctx.record_time("poisson2d_spsolve", measure(lambda: spsolve(L, rhs), repeats=ctx.size(3, 2), warmup=0))

    def robertson(t, y):
        return [-0.04 * y[0] + 1e4 * y[1] * y[2], 0.04 * y[0] - 1e4 * y[1] * y[2] - 3e7 * y[1] ** 2, 3e7 * y[1] ** 2]
    ctx.record_time("stiff_ode_bdf", measure(lambda: solve_ivp(robertson, (0, 1e5), [1, 0, 0], method="BDF", rtol=1e-8, atol=1e-10),
                                             repeats=ctx.repeats))


@bench("ds.xgboost", "XGBoost hist training on CPU (and CUDA when present)", modules=["xgboost", "numpy"])
def xgboost_bench(ctx: Context) -> None:
    import numpy as np
    import xgboost as xgb
    rng = np.random.default_rng(0)
    n = ctx.size(2_000_000, 100_000)
    X = rng.random((n, 40), dtype=np.float32)
    y = (X[:, :5].sum(axis=1) + rng.normal(0, 0.1, n) > 2.5).astype(np.int32)
    dtrain = xgb.DMatrix(X, label=y)
    devices = ["cpu"]
    try:
        import torch
        if torch.cuda.is_available():
            devices.append("cuda")
    except Exception:
        pass
    for dev in devices:
        if not ctx.wants(dev):
            continue
        params = {"tree_method": "hist", "device": dev, "max_depth": 8, "objective": "binary:logistic"}
        st = measure(lambda: xgb.train(params, dtrain, num_boost_round=ctx.size(200, 30)), repeats=ctx.size(2, 1), warmup=0)
        ctx.record_time("train", st, device=dev)
