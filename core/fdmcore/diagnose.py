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


_BOWDEN_PRINTERS = {"prusa_mini"}
_CROSSING_INFILLS = {"grid", "triangles", "cubic", "tri-hexagon", "trihexagon"}


def _setting_float(settings: dict[str, str], *keys: str) -> float | None:
    for k in keys:
        raw = settings.get(k)
        if raw is None or raw == "":
            continue
        tok = str(raw).split(",")[0].strip().rstrip("%")
        try:
            return float(tok)
        except ValueError:
            continue
    return None


def _setting_str(settings: dict[str, str], *keys: str) -> str | None:
    for k in keys:
        raw = settings.get(k)
        if raw is not None and str(raw).strip():
            return str(raw).split(",")[0].strip().strip('"').lower()
    return None


def _is_bowden(profile: Profile, settings: dict[str, str]) -> bool:
    base = profile.printer.get("based_on", profile.printer_id)
    if profile.printer_id in _BOWDEN_PRINTERS or base in _BOWDEN_PRINTERS:
        return True
    ext = _setting_str(settings, "extruder_type", "machine_extruder_type") or ""
    return "bowden" in ext


def _active_temps(tp, target: str) -> tuple[float | None, float | None]:
    """Return ``(first_layer_temp_c, print_temp_c)`` for nozzle or bed from M104/M109/M140/M190 events,
    ignoring end-of-print cooldown (S0) after the last part extrusion."""
    temps = getattr(tp, "temps", None)
    if not temps or not len(temps["line"]):
        return None, None
    part_idx = [i for i, k in enumerate(tp.kind) if k in (0, 1, 2)]  # WALL/SOLID/SPARSE
    if not part_idx:
        return None, None
    first_part = part_idx[0]
    last_part = part_idx[-1]
    layer0_end = first_part
    for i in part_idx:
        if tp.layer[i] == 0:
            layer0_end = i
        else:
            break

    evs = [
        (int(temps["line"][i]), float(temps["temp_c"][i]))
        for i in range(len(temps["line"]))
        if temps["target"][i] == target and int(temps["line"][i]) <= last_part
    ]
    if not evs:
        return None, None
    # Active temp during layer 0: last positive setpoint at or before end of layer 0 (or first positive setpoint).
    l0_vals = [temp for ln, temp in evs if ln <= layer0_end and temp > 0]
    first_t = l0_vals[-1] if l0_vals else next((temp for _, temp in evs if temp > 0), None)
    # Active temp after layer 0 (layers >= 1): last positive setpoint after layer 0, else layer 0's setpoint.
    later_vals = [temp for ln, temp in evs if ln > layer0_end and temp > 0]
    later_t = later_vals[-1] if later_vals else first_t
    return first_t, later_t


def _gcode_at_z(tp, z_mm: float) -> dict[str, Any] | None:
    """Layer-level metrics and local step changes around ``z_mm`` (±1.5 mm)."""
    import numpy as np

    from .gcode import PART_KINDS, layer_times

    if not len(tp.layer_z):
        return None
    idx = int(np.argmin(np.abs(tp.layer_z - float(z_mm))))
    mask = (tp.layer == idx) & np.isin(tp.kind, PART_KINDS)
    if not mask.any():
        mask = tp.layer == idx
    lt = layer_times(tp)
    layer_t = float(lt["seconds"][idx]) if idx < len(lt["seconds"]) else 0.0
    dt = np.maximum(tp.t1[mask] - tp.t0[mask], 1e-4)
    flows = tp.volume[mask] / dt
    speed = float(np.median(tp.speed[mask])) if mask.any() else 0.0
    fan_pct = int(round(float(np.median(tp.part_fan[mask])) * 100)) if mask.any() else 0
    peak_flow = round(float(np.percentile(flows, 95)), 1) if len(flows) else 0.0

    # Travel moves whose next printed line sits on this layer.
    tr_lines = tp.travel["line"]
    travels = int(np.sum((tr_lines >= 0) & (tr_lines < len(tp.layer)) & (tp.layer[np.minimum(tr_lines, len(tp.layer) - 1)] == idx))) if len(tr_lines) else 0

    step_changes: list[str] = []
    near = np.flatnonzero(np.abs(tp.layer_z - float(z_mm)) <= 1.5)
    if len(near) >= 2:
        lo_i, hi_i = int(near[0]), int(near[-1])
        m_lo = (tp.layer == lo_i) & np.isin(tp.kind, PART_KINDS)
        m_hi = (tp.layer == hi_i) & np.isin(tp.kind, PART_KINDS)
        if m_lo.any() and m_hi.any():
            f0, f1 = float(np.median(tp.part_fan[m_lo])) * 100, float(np.median(tp.part_fan[m_hi])) * 100
            if abs(f1 - f0) >= 25:
                step_changes.append(f"Part fan jumped from {f0:.0f}% to {f1:.0f}% near Z = {z_mm:.1f} mm")
            s0, s1 = float(np.median(tp.speed[m_lo])), float(np.median(tp.speed[m_hi]))
            if s0 > 1 and abs(s1 - s0) / max(s0, 1.0) >= 0.45:
                step_changes.append(f"Print speed jumped from {s0:.0f} to {s1:.0f} mm/s near Z = {z_mm:.1f} mm")

    return {
        "layer_index": idx,
        "z_mm": round(float(tp.layer_z[idx]), 2),
        "speed_mm_s": round(speed, 1),
        "fan_pct": fan_pct,
        "peak_flow_mm3s": peak_flow,
        "layer_time_s": round(layer_t, 1),
        "travel_count": travels,
        "step_changes": step_changes,
    }


def audit_gcode(
    data: bytes | str,
    profile: Profile,
    z_mm: float | None = None,
) -> dict[str, Any]:
    """Audit a sliced ``.gcode``, ``.bgcode``, or ``.gcode.3mf`` for common failure slip-ups (T-695).

    Does not require a 3D STL to be loaded. Works across OrcaSlicer, Bambu Studio, PrusaSlicer and Cura
    by checking real G-code commands (M104/M109, M140/M190, M106/M107, M204, extrusions, retractions)
    first and falling back to slicer comment settings where present.
    """
    import numpy as np

    from .gcode import MOTION_KEYS, PART_KINDS, SUPPORT, fan_levels, layer_times, parse, unpack_gcode

    raw, extra_settings = unpack_gcode(data)
    tp = parse(raw, extra_settings)
    mat = profile.material
    mname = mat.get("name", profile.material_id)
    settings = tp.settings or {}
    part_mask = np.isin(tp.kind, PART_KINDS)
    if not part_mask.any():
        part_mask = np.ones(len(tp.layer), dtype=bool)

    flags: list[dict[str, Any]] = []

    def add_flag(
        fid: str,
        severity: str,
        title: str,
        msg_key: str,
        params: dict[str, Any],
        symptom_hints: list[str],
        measured: Any = None,
        recommended: Any = None,
    ) -> None:
        m = _msg(msg_key, **params)
        flags.append({
            "id": fid,
            "severity": severity,
            "title": title,
            "detail": format_message(m),
            "message": m,
            "symptom_hints": symptom_hints,
            "measured": measured,
            "recommended": recommended,
        })

    # 1. Temperatures: M104/M109 (nozzle) and M140/M190 (bed), falling back to slicer settings.
    noz_l0, noz_mid = _active_temps(tp, "nozzle")
    if noz_mid is None:
        noz_mid = _setting_float(settings, "nozzle_temperature", "temperature", "material_print_temperature")
    if noz_l0 is None:
        noz_l0 = _setting_float(settings, "nozzle_temperature_initial_layer", "first_layer_temperature") or noz_mid

    bed_l0, bed_mid = _active_temps(tp, "bed")
    if bed_mid is None:
        bed_mid = _setting_float(settings, "hot_plate_temp", "textured_plate_temp", "cool_plate_temp",
                                 "bed_temperature", "material_bed_temperature")
    if bed_l0 is None:
        bed_l0 = _setting_float(settings, "hot_plate_temp_initial_layer", "textured_plate_temp_initial_layer",
                                "first_layer_bed_temperature") or bed_mid

    nom_noz = float(mat["nozzle_temp_c"])
    nom_bed = float(mat["bed_temp_c"])
    soft_c = float(mat.get("softening_c", nom_bed))

    # Typical filament datasheet print-temp window is ~±15–20 °C around nominal (Prusament / Bambu / Polymaker TDS).
    if noz_mid is not None and noz_mid < nom_noz - 20:
        add_flag(
            "nozzle_temp_low",
            "problem",
            "Nozzle temperature too low",
            "diagnose.gcode.nozzle_temp_low",
            {"temp": int(round(noz_mid)), "material": mname, "expected": int(round(nom_noz))},
            ["layer_split", "under_extrusion", "clog_heat_creep", "broke_in_use"],
            measured=round(noz_mid, 1),
            recommended=int(round(nom_noz)),
        )
    elif noz_mid is not None and noz_mid > nom_noz + 20:
        add_flag(
            "nozzle_temp_high",
            "warn",
            "Nozzle temperature too high",
            "diagnose.gcode.nozzle_temp_high",
            {"temp": int(round(noz_mid)), "material": mname, "expected": int(round(nom_noz))},
            ["stringing", "rough_overhang", "sagging_hole", "clog_heat_creep", "seam_blobs", "support_scarring"],
            measured=round(noz_mid, 1),
            recommended=int(round(nom_noz)),
        )

    if bed_l0 is not None and nom_bed >= 40 and bed_l0 < nom_bed - 15:
        add_flag(
            "bed_temp_low",
            "warn",
            "Bed temperature too low",
            "diagnose.gcode.bed_temp_low",
            {"temp": int(round(bed_l0)), "material": mname, "expected": int(round(nom_bed))},
            ["warped_corner", "came_loose", "poor_first_layer"],
            measured=round(bed_l0, 1),
            recommended=int(round(nom_bed)),
        )
    # Bed hotter than softening point + 15 °C and > nom_bed + 10 °C softens bottom layers (Prusa KB elephant foot).
    if bed_mid is not None and bed_mid > max(nom_bed + 10, soft_c + 15):
        add_flag(
            "bed_temp_high_elephant_foot",
            "warn",
            "Bed temperature too hot after layer 1",
            "diagnose.gcode.bed_temp_high_elephant_foot",
            {"temp": int(round(bed_mid)), "material": mname, "soft": int(round(soft_c))},
            ["elephant_foot", "holes_wrong_size"],
            measured=round(bed_mid, 1),
            recommended=int(round(nom_bed)),
        )

    # 2. First-layer cooling fan (M106 on layer 0 — Ellis' Guide / OrcaSlicer defaults keep layer 1 fan at 0%).
    layer0_part = part_mask & (tp.layer == 0)
    if layer0_part.any():
        l0_fan = float(np.max(tp.part_fan[layer0_part]))
        if l0_fan > 0.05:
            add_flag(
                "fan_on_first_layers",
                "problem",
                "Cooling fan on during layer 1",
                "diagnose.gcode.fan_on_first_layers",
                {"pct": int(round(l0_fan * 100))},
                ["warped_corner", "came_loose", "poor_first_layer"],
                measured=int(round(l0_fan * 100)),
                recommended=0,
            )

    # 3. High part cooling fan on warp-prone materials (ABS/ASA/PC — Prusa KB layer separation).
    upper_part = part_mask & (tp.layer >= 2)
    if upper_part.any() and mat.get("warp_risk") == "high":
        med_fan = float(np.median(tp.part_fan[upper_part]))
        if med_fan > 0.40:
            add_flag(
                "fan_high_for_material",
                "warn",
                "High cooling fan on shrinking plastic",
                "diagnose.gcode.fan_high_for_material",
                {"pct": int(round(med_fan * 100)), "material": mname},
                ["warped_corner", "layer_split", "broke_in_use"],
                measured=int(round(med_fan * 100)),
                recommended=20,
            )

    # 4. Side auxiliary fan (Bambu P2) high on upper layers (Bambu Lab Wiki warping guidance).
    if "P2" in tp.fan_names and upper_part.any():
        aux = fan_levels(tp, "P2")
        aux_peak = float(np.max(aux[upper_part]))
        if aux_peak > 0.40:
            add_flag(
                "aux_fan_high",
                "warn",
                "Auxiliary side fan running high",
                "diagnose.gcode.aux_fan_high",
                {"pct": int(round(aux_peak * 100))},
                ["warped_corner", "came_loose", "layer_split"],
                measured=int(round(aux_peak * 100)),
                recommended=20,
            )

    # 5. First layer speed > 45 mm/s (Ellis' Print Tuning Guide: slow layer 1 to 20–30 mm/s for adhesion).
    first_speed = float(np.median(tp.speed[layer0_part])) if layer0_part.any() else None
    if first_speed is not None and first_speed > 45.0:
        add_flag(
            "fast_first_layer",
            "warn",
            "First layer prints too fast",
            "diagnose.gcode.fast_first_layer",
            {"speed": int(round(first_speed))},
            ["came_loose", "poor_first_layer", "warped_corner"],
            measured=round(first_speed, 1),
            recommended=25,
        )

    # 6. Volumetric flow above material's hotend melt limit (presets.yaml max_flow_mm3s, 15% margin).
    dt = tp.t1[part_mask] - tp.t0[part_mask]
    valid_dt = dt >= 0.01
    peak_flow = None
    if valid_dt.any():
        flows = tp.volume[part_mask][valid_dt] / dt[valid_dt]
        peak_flow = float(np.percentile(flows, 95))
        max_flow = float(mat["max_flow_mm3s"])
        if peak_flow > max_flow * 1.15:
            add_flag(
                "flow_exceeds_material",
                "problem",
                "Volumetric flow exceeds hotend melt limit",
                "diagnose.gcode.flow_exceeds_material",
                {"flow": round(peak_flow, 1), "material": mname, "limit": round(max_flow, 1)},
                ["under_extrusion", "layer_split", "top_gaps_pillowing"],
                measured=round(peak_flow, 1),
                recommended=round(max_flow, 1),
            )

    # 7. Retraction checks: too long for direct drive (> 1.8 mm — Bambu Wiki / Prusa KB heat creep) or absent.
    ret_mm = tp.retracts["mm"]
    neg_ret = np.abs(ret_mm[(ret_mm < -0.01) & np.isfinite(ret_mm)]) if len(ret_mm) else np.zeros(0)
    retract_med = float(np.median(neg_ret)) if len(neg_ret) else _setting_float(settings, "retraction_length", "retract_length")
    if retract_med is not None and retract_med > 1.8 and not _is_bowden(profile, settings):
        add_flag(
            "excessive_retraction",
            "warn",
            "Retraction too long for direct drive",
            "diagnose.gcode.excessive_retraction",
            {"mm": round(retract_med, 1)},
            ["clog_heat_creep", "under_extrusion"],
            measured=round(retract_med, 2),
            recommended=0.8,
        )
    elif len(neg_ret) == 0 and (retract_med is None or retract_med <= 0.01):
        tr_p0, tr_p1 = tp.travel["p0"], tp.travel["p1"]
        long_travels = int(np.sum(np.linalg.norm(tr_p1 - tr_p0, axis=1) > 8.0)) if len(tr_p0) else 0
        if long_travels >= 3:
            add_flag(
                "no_retraction",
                "warn",
                "No retraction during long travels",
                "diagnose.gcode.no_retraction",
                {},
                ["stringing"],
                measured=0,
                recommended=0.8,
            )

    # 8. Crossing infill pattern (grid / cubic / triangles — nozzle collision risk).
    infill_pat = _setting_str(settings, "sparse_infill_pattern", "fill_pattern", "infill_pattern")
    if infill_pat in _CROSSING_INFILLS:
        add_flag(
            "crossing_infill_pattern",
            "warn",
            "Crossing infill pattern can catch the nozzle",
            "diagnose.gcode.crossing_infill_pattern",
            {"pattern": infill_pat},
            ["came_loose", "layer_shift"],
            measured=infill_pat,
            recommended="gyroid",
        )

    # 9. Zero / welded support Z gap (matches checks.setup_support_gap_zero).
    has_support = bool(np.any(tp.kind == SUPPORT)) or _setting_str(settings, "enable_support", "support_material") in ("1", "true", "yes")
    sup_gap = _setting_float(settings, "support_top_z_distance", "support_material_contact_distance", "support_z_distance")
    if has_support and sup_gap is not None and sup_gap <= 0.05 and not profile.multi_material:
        add_flag(
            "support_gap_zero",
            "problem",
            "No vertical gap above supports",
            "diagnose.gcode.support_gap_zero",
            {"gap": round(sup_gap, 2)},
            ["support_scarring"],
            measured=round(sup_gap, 2),
            recommended=0.2,
        )

    # 10. Very short layer times without cooling slowdown (layers above 1, excluding top cap).
    lt = layer_times(tp)
    if len(lt["seconds"]) >= 4:
        mid_times = lt["seconds"][2:-1]
        limit_s = min(float(mat["min_layer_time_s"]) * 0.65, 5.0)
        fast_layers = mid_times[mid_times < limit_s]
        if len(fast_layers) >= 2:
            min_t = float(np.min(fast_layers))
            add_flag(
                "short_layer_time",
                "warn",
                "Very short layer times (not enough cooling)",
                "diagnose.gcode.short_layer_time",
                {"sec": round(min_t, 1), "material": mname, "limit": int(round(float(mat["min_layer_time_s"])))},
                ["rough_overhang", "layer_shift"],
                measured=round(min_t, 1),
                recommended=int(round(float(mat["min_layer_time_s"]))),
            )

    # 11. Too few top solid layers (< 3 — Prusa KB pillowing / Simplify3D top gaps).
    top_layers = _setting_float(settings, "top_shell_layers", "top_solid_layers", "top_layers")
    if top_layers is not None and 0 < top_layers < 3:
        add_flag(
            "too_few_top_layers",
            "warn",
            "Too few top solid layers",
            "diagnose.gcode.too_few_top_layers",
            {"layers": int(round(top_layers))},
            ["top_gaps_pillowing"],
            measured=int(round(top_layers)),
            recommended=4,
        )

    # 12. Layer height > 0.75 × nozzle (matches checks.setup_layer_too_thick).
    lh_med = _setting_float(settings, "layer_height")
    if lh_med is None and part_mask.any():
        lh_med = float(np.median(tp.layer_height[part_mask]))
    nozzle_mm = float(profile.nozzle)
    if lh_med is not None and lh_med > 0.75 * nozzle_mm + 0.01:
        add_flag(
            "layer_too_thick",
            "warn",
            "Layer height too thick for nozzle",
            "diagnose.gcode.layer_too_thick",
            {"lh": round(lh_med, 2), "nozzle": profile.nozzle},
            ["layer_split", "under_extrusion", "missing_detail", "broke_in_use"],
            measured=round(lh_med, 2),
            recommended=round(0.5 * nozzle_mm, 2),
        )

    # 13. Excessive acceleration (M204 / outer_wall_acceleration).
    accel_limit = 5000.0 if profile.printer.get("moving_bed") else 9000.0
    accel_vals = []
    if len(tp.motion["key"]):
        accel_key = MOTION_KEYS.index("accel")
        m_acc = tp.motion["value"][tp.motion["key"] == accel_key]
        if len(m_acc):
            accel_vals.append(float(np.max(m_acc)))
    ow_acc = _setting_float(settings, "outer_wall_acceleration", "external_perimeter_acceleration", "acceleration_wall_0")
    if ow_acc is not None:
        accel_vals.append(ow_acc)
    if accel_vals and max(accel_vals) > accel_limit:
        add_flag(
            "high_outer_wall_accel",
            "warn",
            "High acceleration can cause ringing or layer shifts",
            "diagnose.gcode.high_outer_wall_accel",
            {"accel": int(round(max(accel_vals)))},
            ["ghosting_ringing", "layer_shift"],
            measured=int(round(max(accel_vals))),
            recommended=3500,
        )

    # 14. No brim on warp-prone material.
    brim_type = _setting_str(settings, "brim_type", "adhesion_type")
    brim_w = _setting_float(settings, "brim_width")
    if mat.get("warp_risk") in ("medium", "high") and (
        brim_type in ("no_brim", "none", "skirt") or (brim_w is not None and brim_w <= 0)
    ):
        add_flag(
            "no_brim",
            "info",
            "No brim on warp-prone material",
            "diagnose.gcode.no_brim",
            {"material": mname},
            ["warped_corner", "came_loose"],
            measured=0,
            recommended=8,
        )

    flags.sort(key=lambda fl: _SEV_RANK.get(fl["severity"], 3))
    return {
        "slicer": tp.slicer,
        "firmware": tp.firmware,
        "layers": int(len(tp.layer_z)),
        "height_mm": round(float(tp.layer_z[-1]), 2) if len(tp.layer_z) else 0.0,
        "print_time_min": round(float(tp.total_s) / 60.0, 1),
        "nozzle_temp_c": round(noz_mid, 1) if noz_mid is not None else None,
        "bed_temp_c": round(bed_mid, 1) if bed_mid is not None else None,
        "first_layer_speed_mm_s": round(first_speed, 1) if first_speed is not None else None,
        "peak_flow_mm3s": round(peak_flow, 1) if peak_flow is not None else None,
        "retract_mm": round(retract_med, 2) if retract_med is not None else None,
        "flags": flags,
        "at_z": _gcode_at_z(tp, z_mm) if z_mm is not None else None,
    }
