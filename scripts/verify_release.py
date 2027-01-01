"""Verify the committed models and application imports without external services."""
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    import sklearn
    from sklearn.exceptions import InconsistentVersionWarning

    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    pin = re.search(r"^scikit-learn==([^\s]+)", requirements, re.MULTILINE)
    if not pin or sklearn.__version__ != pin.group(1):
        raise RuntimeError("Installed scikit-learn does not match requirements.txt")

    with tempfile.TemporaryDirectory(prefix="cashpulse-release-") as temporary:
        os.environ.update(
            CASHPULSE_ENV="test",
            CASHPULSE_SECRET="release-check-local-only",
            CASHPULSE_DB_PATH=str(Path(temporary) / "check.db"),
            DATABASE_URL="",
            SUPABASE_URL="",
            SUPABASE_SECRET_KEY="",
            SUPABASE_SERVICE_ROLE_KEY="",
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", InconsistentVersionWarning)
            from backend import main as app
            from backend.version import VERSION

        metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        if VERSION != metadata["project"]["version"] or app.app.version != VERSION:
            raise RuntimeError("Release versions disagree")
        if app.nlp_model is None or app.chatbot_engine is None:
            raise RuntimeError("A required model failed to load")
        predictions = list(app.nlp_model.predict([
            "Monthly electricity bill expense",
            "Office rent payment expense",
        ]))
        if predictions != ["Utilities", "Rent"]:
            raise RuntimeError("Transaction categorizer failed its sample predictions")
        intent, _ = app.chatbot_engine.predict_intent("What is my cash runway?")
        if intent != "check_cash_runway":
            raise RuntimeError("Chatbot failed its sample prediction")
    print(f"CashPulse {VERSION} release checks passed")


if __name__ == "__main__":
    main()
