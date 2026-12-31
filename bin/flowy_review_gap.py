"""Missing reviewers of a revmux round: read manifest and events, decide the outcome (stub; task 1 of 921)."""
import subprocess


def reason(text):
    return ""


def resets(text):
    return ""


def read_round(round_dir):
    return None, [], []


def missing_entries(manifest, events):
    return []


def finished(manifest, missing):
    return []


def decide(missing, finished):
    return "", ""


def need_text(task_n, missing):
    return ""


def raise_need(feature_dir, task_n, text, run=subprocess.run):
    return False
