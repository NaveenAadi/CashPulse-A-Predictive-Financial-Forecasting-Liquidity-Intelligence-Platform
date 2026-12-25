import os
import json
import warnings
warnings.filterwarnings("ignore")

import joblib
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from sklearn.model_selection import train_test_split, StratifiedKFold, cross_val_score
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import Pipeline
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.svm import LinearSVC
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score, precision_recall_fscore_support,
    confusion_matrix, classification_report,
    mean_absolute_error, mean_squared_error
)

def build_fourier_features(day_indices, period=30.44, order=4):
    X = [day_indices, (day_indices ** 2) / 10000.0]
    for k in range(1, order + 1):
        X.append(np.sin(2 * np.pi * k * day_indices / period))
        X.append(np.cos(2 * np.pi * k * day_indices / period))
    # Weekly seasonality
    for k in range(1, 3):
        X.append(np.sin(2 * np.pi * k * day_indices / 7.0))
        X.append(np.cos(2 * np.pi * k * day_indices / 7.0))
    return np.column_stack(X)

def train_all_models(data_path="data/pakistani_sme_transactions.csv", out_dir="ml"):
    os.makedirs(out_dir, exist_ok=True)
    df = pd.read_csv(data_path)
    df["date"] = pd.to_datetime(df["date"])

    # ── MODEL 1: NLP TRANSACTION CATEGORIZER ─────────────────────────
    X_text = df["description"].astype(str) + " " + df["type"].astype(str)
    y_cat = df["category"].astype(str)

    X_train, X_test, y_train, y_test = train_test_split(
        X_text, y_cat, test_size=0.20, random_state=42, stratify=y_cat
    )

    candidates = {
        "LogisticRegression": Pipeline([
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), max_features=3000, sublinear_tf=True)),
            ("clf", LogisticRegression(max_iter=1000, C=5.0))
        ]),
        "LinearSVC": Pipeline([
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), max_features=3000, sublinear_tf=True)),
            ("clf", LinearSVC(C=1.0, random_state=42))
        ]),
        "RandomForest": Pipeline([
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), max_features=2000)),
            ("clf", RandomForestClassifier(n_estimators=150, random_state=42))
        ])
    }

    nlp_results = {}
    best_name, best_acc, best_model = None, -1.0, None
    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)

    for name, pipe in candidates.items():
        pipe.fit(X_train, y_train)
        preds = pipe.predict(X_test)
        acc = accuracy_score(y_test, preds)
        prec, rec, f1, _ = precision_recall_fscore_support(y_test, preds, average="weighted", zero_division=0)
        cv_acc = float(np.mean(cross_val_score(pipe, X_text, y_cat, cv=cv, scoring="accuracy")))
        nlp_results[name] = {
            "test_accuracy": round(acc * 100, 2),
            "cv_5fold_accuracy": round(cv_acc * 100, 2),
            "precision": round(prec * 100, 2),
            "recall": round(rec * 100, 2),
            "f1_score": round(f1 * 100, 2)
        }
        if acc > best_acc:
            best_acc, best_name, best_model = acc, name, pipe

    joblib.dump(best_model, os.path.join(out_dir, "categorizer_model.joblib"))

    # Confusion Matrix plot
    y_pred_best = best_model.predict(X_test)
    labels = sorted(y_cat.unique())
    cm = confusion_matrix(y_test, y_pred_best, labels=labels)
    fig, ax = plt.subplots(figsize=(8.5, 6.5))
    im = ax.imshow(cm, cmap="Blues")
    ax.set_xticks(range(len(labels)))
    ax.set_yticks(range(len(labels)))
    ax.set_xticklabels(labels, rotation=40, ha="right", fontsize=9)
    ax.set_yticklabels(labels, fontsize=9)
    for i in range(len(labels)):
        for j in range(len(labels)):
            ax.text(j, i, str(cm[i, j]), ha="center", va="center",
                    color="white" if cm[i, j] > cm.max() / 2 else "#0f172a", fontsize=9, fontweight="bold")
    ax.set_title(f"NLP Transaction Categorizer — Confusion Matrix ({best_name}, Acc: {best_acc*100:.2f}%)", fontsize=11, fontweight="bold")
    ax.set_xlabel("Predicted Category")
    ax.set_ylabel("Actual Category")
    plt.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    plt.tight_layout()
    plt.savefig(os.path.join(out_dir, "confusion_matrix.png"), dpi=150)
    plt.close()

    # ── MODEL 2: 90-DAY CASH FLOW TIME-SERIES FORECASTER ──────────────
    daily = df.groupby("date", as_index=False).agg(
        y=("balance", "last"),
        inflow=("credit", "sum"),
        outflow=("debit", "sum")
    ).sort_values("date").reset_index(drop=True)
    daily.rename(columns={"date": "ds"}, inplace=True)

    # Holdout split: last 45 days for ground-truth validation
    horizon = 45
    train_ts = daily.iloc[:-horizon].copy()
    test_ts = daily.iloc[-horizon:].copy()

    used_engine = "Facebook Prophet"
    try:
        from prophet import Prophet
        m = Prophet(daily_seasonality=False, weekly_seasonality=True, yearly_seasonality=False)
        m.add_seasonality(name="monthly", period=30.5, fourier_order=5)
        m.fit(train_ts[["ds", "y"]])
        future = m.make_future_dataframe(periods=horizon)
        fcst = m.predict(future).tail(horizon)
        y_pred_ts = np.maximum(0, fcst["yhat"].values)
        y_lower = np.maximum(0, fcst["yhat_lower"].values)
        y_upper = np.maximum(0, fcst["yhat_upper"].values)
    except Exception:
        used_engine = "Additive Fourier Trend-Seasonality (Prophet-Compatible)"
        t_train = np.arange(len(train_ts), dtype=float)
        t_test = np.arange(len(train_ts), len(daily), dtype=float)
        X_tr_ts = build_fourier_features(t_train)
        X_te_ts = build_fourier_features(t_test)
        ts_model = Ridge(alpha=10.0)
        ts_model.fit(X_tr_ts, train_ts["y"].values)
        y_pred_ts = np.maximum(0, ts_model.predict(X_te_ts))
        resid_std = float(np.std(train_ts["y"].values - ts_model.predict(X_tr_ts)))
        y_lower = np.maximum(0, y_pred_ts - 1.64 * resid_std)
        y_upper = y_pred_ts + 1.64 * resid_std

    y_true_ts = test_ts["y"].values
    mae = float(mean_absolute_error(y_true_ts, y_pred_ts))
    rmse = float(np.sqrt(mean_squared_error(y_true_ts, y_pred_ts)))
    mape = float(np.mean(np.abs((y_true_ts - y_pred_ts) / np.maximum(y_true_ts, 1.0))) * 100)
    forecast_accuracy = round(max(0.0, 100.0 - mape), 2)

    # Forecast Evaluation Plot
    fig, ax = plt.subplots(figsize=(9.5, 4.8))
    ax.plot(train_ts["ds"].tail(60), train_ts["y"].tail(60) / 1e6, label="Historical Balance (Train)", color="#4f46e5", linewidth=2)
    ax.plot(test_ts["ds"], y_true_ts / 1e6, label="Actual Balance (Ground Truth)", color="#16a34a", linewidth=2.2)
    ax.plot(test_ts["ds"], y_pred_ts / 1e6, label="Predicted Balance", color="#ef4444", linestyle="--", linewidth=2.2)
    ax.fill_between(test_ts["ds"], y_lower / 1e6, y_upper / 1e6, color="#fca5a5", alpha=0.25, label="90% Confidence Band")
    ax.set_title(f"Cash Flow Forecast Validation ({used_engine}) — Accuracy: {forecast_accuracy}% (MAPE: {mape:.2f}%)", fontsize=11, fontweight="bold")
    ax.set_ylabel("Balance (PKR Millions)")
    ax.set_xlabel("Date")
    ax.grid(alpha=0.25)
    ax.legend(loc="best", fontsize=8.5)
    plt.tight_layout()
    plt.savefig(os.path.join(out_dir, "forecast_evaluation.png"), dpi=150)
    plt.close()

    metrics = {
        "dataset": {
            "total_transactions": int(len(df)),
            "date_range": f"{df['date'].min().strftime('%Y-%m-%d')} to {df['date'].max().strftime('%Y-%m-%d')}",
            "categories": labels,
            "banks": sorted(df["bank"].unique().tolist())
        },
        "nlp_categorizer": {
            "best_model": best_name,
            "all_models": nlp_results
        },
        "time_series_forecaster": {
            "engine": used_engine,
            "holdout_days": horizon,
            "mae_pkr": round(mae, 2),
            "rmse_pkr": round(rmse, 2),
            "mape_percent": round(mape, 2),
            "forecast_accuracy_percent": forecast_accuracy
        }
    }

    with open(os.path.join(out_dir, "model_metrics.json"), "w", encoding="utf-8") as f:
        json.dump(metrics, f, indent=2)

    print(json.dumps(metrics, indent=2))
    return metrics

if __name__ == "__main__":
    train_all_models()
