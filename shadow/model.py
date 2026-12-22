"""The plain model: one ridge logistic regression, fitted on completed seasons only."""
from __future__ import annotations

import numpy as np
from scipy.special import expit

RIDGE = 50.0


def fit_predict(F, seasons, y, season, score_mask):
    """Fit on rows from seasons before `season`; return probabilities for rows in `score_mask`."""
    train = np.asarray(seasons) < season
    X = F.values.astype(float)
    mean, sd = X[train].mean(0), X[train].std(0)
    X = np.column_stack([np.ones(len(X)), (X - mean) / np.where(sd > 0, sd, 1)])
    A, t = X[train], np.asarray(y, float)[train]
    penalty = np.r_[0.0, np.full(X.shape[1] - 1, RIDGE)]
    b = np.zeros(X.shape[1])
    for _ in range(12):
        p = expit(A @ b)
        step = np.linalg.solve((A * (p * (1 - p))[:, None]).T @ A + np.diag(penalty), A.T @ (t - p) - penalty * b)
        b += step
        if np.abs(step).max() < 1e-7:
            break
    return expit(X[np.asarray(score_mask)] @ b)


def card(slate, size=8, per_game=2):
    """Rank of each row on the daily card (1..size), 0 if not on it. Needs p, game_pk, batter."""
    rank = np.zeros(len(slate), int)
    games, hitters, n = {}, set(), 0
    p, game, hitter = (slate[c].to_numpy() for c in ("p", "game_pk", "batter"))
    for i in np.argsort(-p, kind="stable"):
        if n == size:
            break
        if games.get(game[i], 0) >= per_game or hitter[i] in hitters:
            continue
        n += 1
        rank[i] = n
        games[game[i]] = games.get(game[i], 0) + 1
        hitters.add(hitter[i])
    return rank
