"""Failed-print diagnosis: symptom catalogue, evidence-based cause ranking, and AI-chat brief (T-693).

Runs natively and in the browser via Pyodide (stdlib + numpy/pyyaml only). No AI is built in;
the app produces a concise paste-ready summary so users can hand their photo + grounded print
context to any AI assistant they already use.
"""

from __future__ import annotations

from typing import Any

from .messages import _msg, format_message
from .profile import Profile, load_data

_SEV_RANK = {"problem": 0, "warn": 1, "info": 2}
_RULE_WEIGHT = {"problem": 0.48, "warn": 0.34, "info": 0.18}
_GCODE_WEIGHT = {"problem": 0.55, "warn": 0.40, "info": 0.22}


def _symptoms_data() -> dict[str, Any]:
    return load_data("symptoms")


def _question_option_label(entry: dict[str, Any], qid: str, opt_id: str) -> str:
    for q in entry.get("questions") or []:
        if q.get("id") == qid:
            for opt in q.get("options") or []:
                if opt.get("id") == opt_id:
                    return str(opt.get("label", opt_id))
    return opt_id


def list_symptoms(
    profile: Profile | None = None,
    findings: list[dict[str, Any]] | None = None,
    gcode_flags: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """All symptoms with metadata, grouping, questions, calibration links and optional hit counts."""
    raw = _symptoms_data()
    rule_set = {f.get("rule") for f in (findings or []) if f.get("rule")}
    gflags = gcode_flags or []
    items = []
    for key, entry in raw["symptoms"].items():
        matched_findings = len(rule_set & set(entry.get("rules") or [])) if rule_set else 0
        matched_gcode = sum(1 for fl in gflags if key in (fl.get("symptom_hints") or []))
        items.append({
            "id": key,
            "label": entry["label"],
            "group": entry.get("group", "walls"),
            "looks_like": entry.get("looks_like", ""),
            "svg": entry.get("svg", f"{key}.svg"),
            "questions": entry.get("questions") or [],
            "calibration": list(entry.get("calibration") or []),
            "matched_findings": matched_findings,
            "matched_gcode": matched_gcode,
        })
    groups = raw.get("groups") or []
    return {"symptoms": items, "groups": groups}


def _combo_hit(combo: str, profile: Profile) -> tuple[float, dict[str, Any] | None]:
    """Evaluate printer + material interaction signals (open+warping, PLA in closed box, abrasive+brass)."""
    printer = profile.printer
    mat = profile.material
    pname = printer.get("name", profile.printer_id)
    mname = mat.get("name", profile.material_id)
    enclosure = printer.get("enclosure", "none")

    if combo == "open_printer_warp_material":
        risk = mat.get("warp_risk", "low")
        if enclosure == "none" and risk in ("medium", "high"):
            w = 0.42 if risk == "high" else 0.26
            return w, _msg("diagnose.reason.combo.open_printer_warp_material", material=mname, printer=pname)
    elif combo == "pla_in_enclosure":
        soft = mat.get("softening_c")
        if enclosure in ("passive", "heated") and soft is not None and float(soft) <= 55:
            return 0.44, _msg("diagnose.reason.combo.pla_in_enclosure", material=mname, printer=pname, temp=int(round(float(soft))))
    elif combo == "abrasive_brass":
        if bool(mat.get("abrasive")) and not bool(printer.get("hardened_nozzle")):
            return 0.44, _msg("diagnose.reason.combo.abrasive_brass", material=mname, printer=pname)
    return 0.0, None


def _printer_hits(spec: dict[str, Any], profile: Profile) -> tuple[float, list[dict[str, Any]]]:
    printer = profile.printer
    pname = printer.get("name", profile.printer_id)
    score, msgs = 0.0, []
    for field, expected in spec.items():
        actual = printer.get(field)
        if field == "moving_bed":
            if bool(actual) is bool(expected):
                score += 0.24
                if expected:
                    msgs.append(_msg("diagnose.reason.printer.moving_bed", printer=pname))
        elif field == "aux_fan":
            if bool(actual) is bool(expected):
                score += 0.22
                if expected:
                    msgs.append(_msg("diagnose.reason.printer.aux_fan", printer=pname))
        elif field == "enclosure":
            allowed = expected if isinstance(expected, list) else [expected]
            if actual in allowed:
                score += 0.18
                key = "diagnose.reason.printer.open" if actual == "none" else "diagnose.reason.printer.enclosure"
                msgs.append(_msg(key, printer=pname))
        elif field == "speed":
            allowed = expected if isinstance(expected, list) else [expected]
            if actual in allowed:
                score += 0.12
                if actual == "fast":
                    msgs.append(_msg("diagnose.reason.printer.fast", printer=pname))
        elif field == "hardened_nozzle":
            if bool(actual) is bool(expected):
                score += 0.14
    return score, msgs


def _material_hits(spec: dict[str, Any], profile: Profile) -> tuple[float, list[dict[str, Any]]]:
    mat = profile.material
    mname = mat.get("name", profile.material_id)
    score, msgs = 0.0, []
    for field, expected in spec.items():
        if field == "warp_risk":
            allowed = expected if isinstance(expected, list) else [expected]
            actual = mat.get("warp_risk", "low")
            if actual in allowed:
                score += 0.22 if actual == "high" else 0.14
                msgs.append(_msg("diagnose.reason.material.warp_risk", material=mname))
        elif field == "hygroscopic":
            allowed = expected if isinstance(expected, list) else [expected]
            actual = mat.get("hygroscopic", "low")
            if actual in allowed:
                score += 0.28 if actual == "high" else 0.20
                msgs.append(_msg("diagnose.reason.material.hygroscopic", material=mname))
        elif field == "abrasive":
            if bool(mat.get("abrasive")) is bool(expected):
                score += 0.22
                if expected:
                    msgs.append(_msg("diagnose.reason.material.abrasive", material=mname))
        elif field == "softening_max_c":
            soft = mat.get("softening_c")
            if soft is not None and float(soft) <= float(expected):
                score += 0.20
                msgs.append(_msg("diagnose.reason.material.softening_low", material=mname, temp=int(round(float(soft)))))
    return score, msgs


def _spot_signal_map(spot: dict[str, Any] | None) -> dict[str, str]:
    """Normalise spot signals into {signal_id: plain_detail}."""
    if not spot:
        return {}
    out: dict[str, str] = {}
    for item in spot.get("signals") or []:
        if isinstance(item, str):
            out[item] = item.replace("_", " ")
        elif isinstance(item, dict) and item.get("id"):
            out[str(item["id"])] = str(item.get("detail") or item["id"].replace("_", " "))
    return out


def rank_causes(
    symptom: str,
    profile: Profile,
    findings: list[dict[str, Any]] | None = None,
    answers: dict[str, str] | None = None,
    spot: dict[str, Any] | None = None,
    gcode_flags: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Score and rank candidate causes for ``symptom`` using printer, material, findings, answers, spot and G-code."""
    data = _symptoms_data()["symptoms"]
    if symptom not in data:
        raise ValueError(f"symptom must be one of {', '.join(data)}")
    entry = data[symptom]
    rules_table = load_data("rules")["rules"]
    findings_by_rule: dict[str, dict[str, Any]] = {}
    for f in findings or []:
        r = f.get("rule")
        if not r:
            continue
        prev = findings_by_rule.get(r)
        if prev is None or _SEV_RANK.get(f.get("severity"), 3) < _SEV_RANK.get(prev.get("severity"), 3):
            findings_by_rule[r] = f

    gflags_by_id: dict[str, dict[str, Any]] = {}
    for fl in gcode_flags or []:
        fid = fl.get("id")
        if not fid:
            continue
        prev = gflags_by_id.get(fid)
        if prev is None or _SEV_RANK.get(fl.get("severity"), 3) < _SEV_RANK.get(prev.get("severity"), 3):
            gflags_by_id[fid] = fl

    spot_signals = _spot_signal_map(spot)
    ans = {str(k): str(v) for k, v in (answers or {}).items() if v}

    ranked: list[dict[str, Any]] = []
    for idx, cause in enumerate(entry.get("causes") or []):
        sig = cause.get("signals") or {}
        base = float(cause.get("base_weight", 0.30))
        score = base
        reason_msgs: list[dict[str, Any]] = []
        matched_rules: list[str] = []
        matched_gcode: list[str] = []
        matched_spot: list[str] = []
        flagged_print = False
        matched_setup = False

        # 1. Check findings on the user's part
        rule_boost = 0.0
        for r in sig.get("rules") or []:
            hit = findings_by_rule.get(r)
            if hit is not None:
                matched_rules.append(r)
                w = _RULE_WEIGHT.get(hit.get("severity"), 0.20)
                rule_boost = min(0.75, rule_boost + (w if len(matched_rules) == 1 else 0.12))
                title = hit.get("title") or rules_table.get(r, {}).get("title") or r
                reason_msgs.append(_msg("diagnose.reason.rule", title=title))
        if matched_rules:
            score += rule_boost
            flagged_print = True

        # 2. G-code audit clues
        gcode_boost = 0.0
        for gid in sig.get("gcode") or []:
            hit = gflags_by_id.get(gid)
            if hit is not None:
                matched_gcode.append(gid)
                w = _GCODE_WEIGHT.get(hit.get("severity"), 0.25)
                gcode_boost = min(0.85, gcode_boost + (w if len(matched_gcode) == 1 else 0.14))
                detail = hit.get("detail") or hit.get("title") or gid.replace("_", " ")
                reason_msgs.append(_msg("diagnose.reason.gcode", detail=detail))
        if matched_gcode:
            score += gcode_boost
            flagged_print = True

        # 3. 3D spot / height inspection clues
        spot_boost = 0.0
        for sid in sig.get("spot") or []:
            if sid in spot_signals:
                matched_spot.append(sid)
                spot_boost = min(0.65, spot_boost + (0.36 if len(matched_spot) == 1 else 0.14))
                reason_msgs.append(_msg("diagnose.reason.spot", detail=spot_signals[sid]))
        if matched_spot:
            score += spot_boost
            flagged_print = True

        # 4. Printer + material combos
        for combo in sig.get("combos") or []:
            w, msg = _combo_hit(combo, profile)
            if w > 0 and msg is not None:
                score += w
                matched_setup = True
                reason_msgs.append(msg)

        # 5. Printer signals
        pw, pmsgs = _printer_hits(sig.get("printer") or {}, profile)
        if pw > 0:
            score += pw
            matched_setup = True
            reason_msgs.extend(pmsgs)

        # 6. Material signals
        mw, mmsgs = _material_hits(sig.get("material") or {}, profile)
        if mw > 0:
            score += mw
            matched_setup = True
            reason_msgs.extend(mmsgs)

        # 7. User's narrowing answers
        for qid, expected in (sig.get("answers") or {}).items():
            if qid not in ans:
                continue
            chosen = ans[qid]
            allowed = expected if isinstance(expected, list) else [expected]
            if chosen in allowed:
                score += 0.34
                matched_setup = True
                label = _question_option_label(entry, qid, chosen)
                reason_msgs.append(_msg("diagnose.reason.answer", answer=label))
            elif chosen != "unsure":
                score -= 0.15

        score = round(max(0.05, score), 3)
        if flagged_print:
            confidence = "flagged_on_print"
        elif score >= 0.55 or (matched_setup and score >= 0.45):
            confidence = "likely_for_setup"
        else:
            confidence = "also_check"
        conf_msg = _msg(f"diagnose.confidence.{confidence}")
        ranked.append({
            "id": cause["id"],
            "title": cause["title"],
            "why": cause["why"],
            "score": score,
            "confidence": confidence,
            "confidence_label": format_message(conf_msg),
            "confidence_message": conf_msg,
            "reasons": [format_message(m) for m in reason_msgs],
            "reason_messages": reason_msgs,
            "fixes": list(cause.get("fixes") or []),
            "calibration": list(cause.get("calibration") or []),
            "matched_rules": matched_rules,
            "matched_gcode": matched_gcode,
            "matched_spot": matched_spot,
            "_order": idx,
            "_base": base,
        })

    ranked.sort(key=lambda c: (-c["score"], -c["_base"], c["_order"]))
    for c in ranked:
        c.pop("_order", None)
        c.pop("_base", None)
    return ranked


def format_ai_brief(
    symptom_entry: dict[str, Any],
    profile: Profile,
    ranked_causes: list[dict[str, Any]],
    on_your_part: list[dict[str, Any]] | None = None,
    answers: dict[str, str] | None = None,
    spot: dict[str, Any] | None = None,
    gcode_flags: list[dict[str, Any]] | None = None,
    part_name: str | None = None,
) -> str:
    """Short, paste-ready Markdown summary designed to go beside a photo in any AI chat."""
    printer = profile.printer
    mat = profile.material
    enclosure = {"none": "open frame (no enclosure)", "passive": "passive enclosure", "heated": "heated chamber"}.get(
        printer.get("enclosure", "none"), printer.get("enclosure", "none")
    )
    motion = "bed-slinger (moving Y bed)" if printer.get("moving_bed") else "stationary / Z-moving bed"
    lines = [
        "Please help diagnose my failed 3D print (photo attached).",
        "",
        f"- **What went wrong:** {symptom_entry['label']}",
        f"- **Printer:** {printer.get('name', profile.printer_id)} ({enclosure}, {motion})",
        f"- **Filament:** {mat.get('name', profile.material_id)} (nozzle {profile.nozzle} mm, layer {profile.layer_height:g} mm)",
    ]
    if part_name:
        lines.append(f"- **Part file:** {part_name}")
    if answers:
        ans_parts = [f"{q['prompt']} -> {_question_option_label(symptom_entry, q['id'], answers[q['id']])}"
                     for q in (symptom_entry.get("questions") or []) if q["id"] in answers and answers[q["id"]]]
        if ans_parts:
            lines.append("- **Details I noticed:** " + "; ".join(ans_parts))
    if spot:
        z = spot.get("z_mm")
        layer = spot.get("layer_index")
        summary = spot.get("summary")
        if summary:
            lines.append(f"- **Failure location on the model:** {summary}")
        elif z is not None:
            loc = f"around Z = {float(z):.1f} mm" + (f" (layer {layer})" if layer is not None else "")
            lines.append(f"- **Failure location on the model:** {loc}")
    if on_your_part:
        lines.append("- **Part geometry findings:** " + "; ".join(f["title"] for f in on_your_part[:5]))
    if gcode_flags:
        lines.append("- **G-code clues:** " + "; ".join(
            fl.get("detail") or fl.get("title") or fl.get("id", "") for fl in gcode_flags[:5]
        ))
    if ranked_causes:
        lines.append("")
        lines.append("**Top candidate causes from our checks:**")
        for i, c in enumerate(ranked_causes[:3], 1):
            why_note = f" ({'; '.join(c['reasons'][:2])})" if c["reasons"] else ""
            lines.append(f"{i}. {c['title']} [{c['confidence_label']}]{why_note}")
    lines.append("")
    lines.append("Please compare my photo with the notes above, tell me which cause looks most likely, and suggest the exact next change to try.")
    return "\n".join(lines)


def diagnose_print(
    symptom: str,
    profile: Profile,
    findings: list[dict[str, Any]] | None = None,
    answers: dict[str, str] | None = None,
    spot: dict[str, Any] | None = None,
    gcode_flags: list[dict[str, Any]] | None = None,
    part_name: str | None = None,
) -> dict[str, Any]:
    """Full failed-print diagnosis: backward-compatible symptom fields + ranked causes + AI-chat brief."""
    data = _symptoms_data()["symptoms"]
    if symptom not in data:
        raise ValueError(f"symptom must be one of {', '.join(data)}")
    entry = data[symptom]
    rules_table = load_data("rules")["rules"]
    mine = sorted(
        (f for f in (findings or []) if f.get("rule") in entry["rules"]),
        key=lambda f: _SEV_RANK.get(f.get("severity"), 3),
    )
    on_your_part = [
        {
            "rule": f["rule"],
            "title": f.get("title") or rules_table[f["rule"]]["title"],
            "detail": f.get("detail", ""),
            "severity": f.get("severity"),
        }
        for f in mine
    ]
    ranked = rank_causes(symptom, profile, findings=findings, answers=answers, spot=spot, gcode_flags=gcode_flags)
    # Deduplicated calibration prints in priority order (top cause first, then symptom defaults)
    cal: list[str] = []
    for c in ranked:
        for k in c.get("calibration") or []:
            if k not in cal:
                cal.append(k)
    for k in entry.get("calibration") or []:
        if k not in cal:
            cal.append(k)

    brief = format_ai_brief(
        entry,
        profile,
        ranked,
        on_your_part=on_your_part,
        answers=answers,
        spot=spot,
        gcode_flags=gcode_flags,
        part_name=part_name,
    )
    return {
        # Backward-compatible fields (T-447 / existing tests)
        "symptom": symptom,
        "label": entry["label"],
        "why": entry["why"],
        "fixes": entry["fixes"],
        "sources": entry["sources"],
        "on_your_part": on_your_part,
        # Expanded diagnosis fields (T-693+)
        "group": entry.get("group", "walls"),
        "looks_like": entry.get("looks_like", ""),
        "svg": entry.get("svg", f"{symptom}.svg"),
        "questions": entry.get("questions") or [],
        "ranked_causes": ranked,
        "calibration": cal,
        "spot_summary": spot,
        "gcode_clues": list(gcode_flags or []),
        "ai_brief": brief,
        "profile_summary": {
            "printer": profile.printer.get("name", profile.printer_id),
            "printer_id": profile.printer_id,
            "material": profile.material.get("name", profile.material_id),
            "material_id": profile.material_id,
            "nozzle": profile.nozzle,
            "enclosure": profile.enclosure,
            "moving_bed": bool(profile.printer.get("moving_bed")),
        },
    }
