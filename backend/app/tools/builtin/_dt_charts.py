"""Day Trader charts (matplotlib, Ren's palette; leading underscore → not a tool module). Synchronous: call them in
a thread."""
from __future__ import annotations

from pathlib import Path
from typing import Any


def tm_chart(path: Path, tm: dict[str, Any], plan: dict[str, Any], title: str, subtitle: str) -> None:
    """The intraday Time Machine as a fan: 90 % and middle-half bands of the replayed price by bar, the median, and
    the entry, stop and target lines."""
    import numpy as np
    from matplotlib.ticker import FuncFormatter

    from app.tools.builtin import analytics as A

    fig, ax = A._fig(9, 4.6)
    bands = np.array([[plan["entry"]] * 5] + tm["bands"], dtype=float)
    times = [tm["from"]] + tm["band_times"]
    x = np.arange(len(bands))
    ax.fill_between(x, bands[:, 0], bands[:, 4], color=A.ACCENT, alpha=0.13, linewidth=0, label="90 % of replays")
    ax.fill_between(x, bands[:, 1], bands[:, 3], color=A.ACCENT, alpha=0.3, linewidth=0, label="Middle half")
    ax.plot(x, bands[:, 2], color=A.INK, linewidth=2, label="Median")
    for label, val, style in (("target", plan["target"], "--"), ("entry", plan["entry"], ":"),
                              ("stop", plan["stop"], "--")):
        ax.axhline(val, color=A.BRONZE if label != "entry" else A.MUTED, linewidth=1.1, linestyle=style)
        ax.text(len(x) - 1, val, f" {label} {val:,.2f}", color=A.SOFT, fontsize=8, va="bottom", ha="right")
    ticks = list(range(0, len(x), max(1, len(x) // 6)))
    ax.set_xticks(ticks)
    ax.set_xticklabels([times[i] for i in ticks])
    ax.set_xlim(0, len(x) - 1)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.1f}"))
    leg = ax.legend(frameon=False, fontsize=8.5, loc="upper left", ncol=3, bbox_to_anchor=(0, 1.1))
    for t in leg.get_texts():
        t.set_color(A.SOFT)
    A._titles(fig, ax, title, subtitle, "IST", "Price (₹)", legend=True)
    A._save_png(fig, path)


def focus_chart(path: Path, focus: list[dict[str, Any]], title: str) -> None:
    """Horizontal bars of the focus scores, best at the top, coloured by what happened to the stock."""
    from app.tools.builtin import analytics as A

    rows = list(reversed(focus))
    fig, ax = A._fig(9, max(2.8, 0.42 * len(rows) + 1.4))
    colours = {"traded": A.ACCENT, "triggered": A.BRONZE, "skipped": A.MUTED, "no_setup": A.MUTED}
    ax.barh([r["symbol"].replace(".NS", "") for r in rows], [r["score"] for r in rows],
            color=[colours.get(r.get("status"), A.SOFT) for r in rows], height=0.6)
    for i, r in enumerate(rows):
        ax.text(r["score"] + 0.8, i, f"{r['score']:.0f}  {r.get('status', '')}", va="center", fontsize=8,
                color=A.SOFT)
    ax.set_xlim(0, 110)
    ax.xaxis.grid(True, color=A.GRID, linewidth=0.8)
    ax.yaxis.grid(False)
    A._titles(fig, ax, title, "Focus score 0-100: breakout, volume, move, news, range", None, None)
    longest = max((len(r["symbol"].replace(".NS", "")) for r in rows), default=6)
    fig.subplots_adjust(left=min(0.3, 0.04 + 0.013 * longest))  # room for the longest ticker
    A._save_png(fig, path)


def equity_chart(path: Path, curve: list[dict[str, Any]], start: float, target: float, loss: float,
                 title: str) -> None:
    """The day's equity by engine tick, against the target and the loss limit."""
    from datetime import datetime

    from matplotlib.ticker import FuncFormatter

    from app.tools.builtin import analytics as A
    from app.tools.builtin._dt_data import IST

    fig, ax = A._fig(9, 4.2)
    if curve:
        xs = [datetime.fromisoformat(p["time"]).astimezone(IST) for p in curve]
        ax.plot(xs, [p["equity"] for p in curve], color=A.INK, linewidth=2)
        import matplotlib.dates as mdates

        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=IST))
    for label, val, col in (("start", start, A.MUTED), ("target", start + target, A.ACCENT),
                            ("loss limit", start - loss, A.BRONZE)):
        ax.axhline(val, color=col, linewidth=1, linestyle="--")
        ax.text(1.0, val, f" {label}", transform=ax.get_yaxis_transform(), color=A.SOFT, fontsize=8, va="bottom",
                ha="right")
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"₹{v:,.0f}"))
    A._titles(fig, ax, title, "Simulated wallet: cash + open positions at live prices", "IST", None)
    A._save_png(fig, path)
