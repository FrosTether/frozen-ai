"""Read a Graysons Qoiner session locally. No chain writes or vault access."""
import argparse
import json
from pathlib import Path
from .backend import Backend


def summary(data):
    if not isinstance(data, dict) or data.get("schema") != "graysons-session-v1":
        raise ValueError("Expected a Graysons Qoiner session")
    if data.get("cap_atoms") != "3300000000000000":
        raise ValueError("Wrong FrostQoin cap")
    seconds = data.get("seconds")
    if type(seconds) is not int or not 0 <= seconds <= 86400:
        raise ValueError("Invalid session duration")
    if data.get("platform") not in ("Twitch", "YouTube", "Local"):
        raise ValueError("Unknown platform")
    height = data.get("observer_height")
    if height is not None and (type(height) is not int or not 0 <= height <= 2**53 - 1):
        raise ValueError("Invalid observer height")
    return (f"{data['platform']} session, {seconds} seconds, {seconds // 300} complete "
            f"five-minute intervals. IceLynx height supplied by user: "
            f"{height if height is not None else 'unknown'}. Unverified. No payout.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("--coach", action="store_true", help="Use local model on port 8080")
    args = parser.parse_args()
    with args.session.open("rb") as source:
        raw = source.read(8193)
    if len(raw) > 8192:
        parser.error("Session file too large")
    report = summary(json.loads(raw))
    print(report)
    if args.coach:
        model = Backend("http://127.0.0.1:8080/v1")
        model.restrict_to_loopback()
        print(model.chat([
            {"role": "system", "content": "Suggest one practical improvement for the next game stream. No payout estimates or claims of verified activity."},
            {"role": "user", "content": report},
        ], max_tokens=150))


if __name__ == "__main__":
    main()
