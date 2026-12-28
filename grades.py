"""Grade goal math: current grade, and what you need on what is left.

All scores and weights are percentages. A class has grading categories (for example
"Midterm 30%"). Each category is split evenly across the dated items linked to it.
"""
import re

LETTER_CUTOFFS = [("A", 93), ("A-", 90), ("B+", 87), ("B", 83), ("B-", 80),
                  ("C+", 77), ("C", 73), ("C-", 70), ("D", 60)]

KIND_WORDS = {
    "exam": ("exam", "midterm", "final", "test"),
    "quiz": ("quiz",),
    "homework": ("homework", "problem set", "assignment", "pset", "hw"),
    "project": ("project", "lab", "paper", "presentation", "case"),
}

GRADE_HEAD = re.compile(r"^\s*(grading|grade\s+breakdown|grade\s+distribution|evaluation|assessment|how\s+you\s+will\s+be\s+graded)\b", re.I)
PAIR_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9 /&'\-]{1,40}?)\s*(?:\((?![^)]*%)[^)]*\)\s*)?(?:[:\-\u2013\u2014=(]\s*)?(\d{1,3}(?:\.\d+)?)\s*%")
NAME_NOISE = re.compile(r"^(and|or|the|total|a|of|is|are|worth|weighted|each|grade[sd]?|grading|based on)\s+", re.I)


def letter_for(pct):
    if pct is None:
        return ""
    for letter, cutoff in LETTER_CUTOFFS:
        if pct >= cutoff:
            return letter
    return "F"


def parse_goal(value):
    """Accept 'A-', '90' or '90%'. Returns a percentage or None."""
    text = str(value or "").strip().upper().replace("%", "")
    for letter, cutoff in LETTER_CUTOFFS:
        if text == letter:
            return float(cutoff)
    try:
        number = float(text)
    except ValueError:
        return None
    return number if 0 < number <= 100 else None


# ------------------------------------------------------------ reading the syllabus

def parse_grading(text):
    """Find lines like 'Midterm 30%' or 'Homework: 20%' on or just after a Grading heading."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not GRADE_HEAD.match(line) or len(line.strip()) > 70:
            continue
        block = [line] if "%" in line else []
        for nxt in lines[i + 1:i + 14]:
            stripped = nxt.strip()
            if not stripped:
                continue
            looks_like_heading = "%" not in stripped and len(stripped) < 40 and not re.search(r"\d", stripped)
            if looks_like_heading and block:
                break
            block.append(nxt)
        found, seen = [], set()
        for ln in block:
            ln = GRADE_HEAD.sub("", ln, count=1) if GRADE_HEAD.match(ln) else ln
            for name, pct in PAIR_RE.findall(ln):
                name = _clean_name(name)
                weight = float(pct)
                if name and 0 < weight <= 100 and name.lower() not in seen:
                    seen.add(name.lower())
                    found.append({"name": name, "weight": weight})
        if found:
            return found[:12]
    return []


def _clean_name(name):
    name = re.sub(r"\s+", " ", name).strip(" -:,;.()")
    for _ in range(3):
        name = NAME_NOISE.sub("", name)
    return name[:60].strip(" -:,;.()")


def normalize_grading(items):
    out, seen = [], set()
    for g in items or []:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "").strip()[:60]
        try:
            weight = float(g.get("weight", g.get("weight_percent")))
        except (TypeError, ValueError):
            continue
        if name and 0 < weight <= 100 and name.lower() not in seen:
            seen.add(name.lower())
            out.append({"name": name, "weight": round(weight, 2)})
    return out[:12]


# ------------------------------------------------------------ linking dated items to categories

def best_category(event, categories):
    """Pick the category a dated item most likely belongs to, or None."""
    title = event["title"].lower()
    best, best_score = None, 0
    for cat in categories:
        name = cat["name"].lower()
        score = 0
        for word in re.findall(r"[a-z]{4,}", name):
            stem = word[:-1] if word.endswith("s") else word
            if stem in title:
                score += 3
        for kw in KIND_WORDS.get(event["kind"], ()):
            if kw in name:
                score += 1
        if score > best_score:
            best, best_score = cat, score
    return best["id"] if best else None


def link_events(conn, class_id):
    cats = conn.execute("SELECT id, name FROM grade_categories WHERE class_id = ?", (class_id,)).fetchall()
    if not cats:
        return
    for e in conn.execute("SELECT id, title, kind FROM events WHERE class_id = ? AND category_id IS NULL", (class_id,)).fetchall():
        cid = best_category(e, cats)
        if cid:
            conn.execute("UPDATE events SET category_id = ? WHERE id = ?", (cid, e["id"]))
    conn.commit()


# ------------------------------------------------------------ the math

def build_items(categories, events):
    """One row per gradable item. A category with no dated item gets a placeholder row."""
    items = []
    for cat in categories:
        linked = [e for e in events if e["category_id"] == cat["id"]]
        if linked:
            share = cat["weight"] / len(linked)
            for e in linked:
                items.append({"event_id": e["id"], "title": e["title"], "category_id": cat["id"], "category": cat["name"],
                              "weight": share, "score": e["score"], "due_date": e["due_date"], "placeholder": False})
        else:
            items.append({"event_id": None, "title": cat["name"], "category_id": cat["id"], "category": cat["name"],
                          "weight": float(cat["weight"]), "score": None, "due_date": "", "placeholder": True})
    return items


def compute(items, goal=None):
    total = sum(i["weight"] for i in items)
    result = {"total_weight": round(total, 2), "has_data": total > 0, "current": None, "current_letter": "",
              "earned": 0.0, "graded_weight": 0.0, "remaining_weight": 0.0, "goal": goal, "goal_letter": letter_for(goal),
              "status": "no_goal", "needed_avg": None, "best_possible": None, "best_letter": "", "worst_possible": None, "rows": []}
    if total <= 0:
        return result
    graded = [i for i in items if i["score"] is not None]
    pending = [i for i in items if i["score"] is None]
    earned = sum(i["weight"] * i["score"] / 100.0 for i in graded)
    gw = sum(i["weight"] for i in graded)
    rw = total - gw
    result.update(earned=round(earned, 2), graded_weight=round(gw, 2), remaining_weight=round(rw, 2))
    if gw > 0:
        result["current"] = round(earned / gw * 100, 1)
        result["current_letter"] = letter_for(result["current"])
    result["worst_possible"] = round(earned / total * 100, 1)
    result["best_possible"] = round((earned + rw) / total * 100, 1)
    result["best_letter"] = letter_for(result["best_possible"])

    rows = []
    for i in items:
        rows.append({**i, "needed": None, "needed_note": ""})
    if goal is not None:
        target = goal * total / 100.0 - earned          # weight-points still to win
        if rw <= 0.0001:
            final = earned / total * 100
            result["final"] = round(final, 1)
            result["status"] = "met" if final + 1e-9 >= goal else "missed"
        else:
            need = target / rw * 100
            result["needed_avg"] = round(need, 1)
            result["status"] = "secured" if need <= 0 else ("reachable" if need <= 100 else "out_of_reach")
            assumed = result["current"] if result["current"] is not None else goal
            for r in rows:
                if r["score"] is not None:
                    continue
                others = rw - r["weight"]
                n = (target - assumed / 100.0 * others) / r["weight"] * 100 if r["weight"] > 0 else None
                if n is not None:
                    r["needed"] = round(min(max(n, 0), 100), 1)
                    r["needed_note"] = "above 100%" if n > 100 else ("already covered" if n <= 0 else "")
    result["rows"] = rows
    result["pending_count"] = len(pending)
    return result


def summarize(conn, class_id):
    """Everything the pages need for one class."""
    cls = conn.execute("SELECT goal_grade FROM classes WHERE id = ?", (class_id,)).fetchone()
    cats = conn.execute("SELECT * FROM grade_categories WHERE class_id = ? ORDER BY position, id", (class_id,)).fetchall()
    events = conn.execute("SELECT * FROM events WHERE class_id = ? ORDER BY due_date, id", (class_id,)).fetchall()
    goal = cls["goal_grade"] if cls else None
    return compute(build_items(cats, events), goal), cats
