"""The snapshot the UI draws: the controller's state turned into display-ready data.

Every string a screen shows is made here, so the UI code only places values, and the
tests can check what a screen will say without a browser.
"""

from . import ring as ring_lib

STATUS = {
    "new": ("Not checked yet", "muted"),
    "checking": ("Checking over SSH...", "muted"),
    "ready": ("Ready", "ok"),
    "noprima": ("prima.cpp not found", "warn"),
    "unreachable": ("Can't connect", "warn"),
    "windows": ("Windows: prima.cpp can't run here", "muted"),
}
CHECKS = ["SSH connected", "prima.cpp started", "layers loaded", "chat server ready"]


def gb(x):
    return f"{x:.1f} GB"


def build(c):
    ring = c.ring_devices()
    model = c.current_model()
    rs = c.ring
    status = rs["status"]
    running = status == "running"

    # ---- devices ----
    devices = []
    for d in c.devices:
        text, kind = STATUS.get(d.status, (d.status, "muted"))
        p = d.probe
        action = None
        if d.status == "noprima":
            action = {"kind": "check", "label": "Check again"} if d.show_build else {"kind": "build", "label": "Show build steps"}
        elif d.status in ("unreachable", "new"):
            action = {"kind": "check", "label": "Retry" if d.status == "unreachable" else "Check"}
        devices.append({
            "id": d.id, "label": d.label,
            "ssh": f"{d.user}@{d.host}" + (f":{d.port}" if d.port != 22 else ""),
            "os": p.distro if p.ok else ("Windows" if p.windows else "-"),
            "spec": f"{p.cores} cores · {gb(p.mem_avail_gb)} of {gb(p.mem_total_gb)} free" if p.ok else "-",
            "prima": (d.prima_dir + (" · with HiGHS" if p.highs else "")
                      + ("" if p.prima_server else " · no llama-server, so not rank 0")) if d.status == "ready"
                     else (f"no llama-cli in {d.prima_dir}" if d.status == "noprima" else "-"),
            "models": ", ".join(sorted(p.models)) if p.models else ("none in " + d.models_dir if p.ok else "-"),
            "status": text, "kind": kind, "detail": d.error if d.status == "unreachable" else "",
            "selected": d.id in c.selected and d.status == "ready",
            "selectable": d.status == "ready",
            "action": action,
            "showBuild": d.status == "noprima" and d.show_build, "buildText": c_build_text(),
        })
    sel = c.ready_selected()
    free = sum(d.probe.mem_avail_gb for d in sel)

    # ---- models ----
    models = []
    copy_busy = bool(c.copy and c.copy["pct"] < 100 and not c.copy["error"])
    for m in c.all_models():
        missing = [d for d in ring if m.file not in d.probe.models]
        source = next((d for d in ring if m.file in d.probe.models), None)
        copying = bool(c.copy and c.copy["file"] == m.file and c.copy["pct"] < 100 and not c.copy["error"])
        if m.url:
            copy_label = f"Download on {len(missing)} device{'s' if len(missing) != 1 else ''}"
        elif source:
            copy_label = f"Copy to {len(missing)} device{'s' if len(missing) != 1 else ''} from {source.label}"
        else:
            copy_label = ""
        models.append({
            "file": m.file, "label": m.label, "selected": m.file == c.model_file,
            "spec": m.file + (f" · {m.size}" if m.size else ""),
            "chips": [{"text": f"{d.label}: {'found' if m.file in d.probe.models else 'missing'}",
                       "ok": m.file in d.probe.models} for d in ring],
            "summary": (f"On all {len(ring)} devices" if ring and not missing else
                        f"On {len(ring) - len(missing)} of {len(ring)} devices") if ring else "Pick devices first",
            "canCopy": bool(missing) and bool(copy_label), "copying": copying,
            "canUpload": bool(missing) and not copy_busy,
            "copyPct": c.copy["pct"] if copying else 0,
            "copyLabel": ("Uploading from this computer..." if c.copy["how"] == "upload" else "Copying...") if copying else copy_label,
            "copyError": c.copy["error"] if (c.copy and c.copy["file"] == m.file) else "",
        })

    # ---- ring and split ----
    halda = c.split_mode == "halda"
    windows = [c.window_for(d) for d in ring]
    per_round = sum(windows)
    ring_rows = [{"id": d.id, "rank": i, "label": d.label, "host": d.host,
                  "nextHost": ring[(i + 1) % len(ring)].host if ring else "",
                  "first": i == 0, "last": i == len(ring) - 1, "window": windows[i],
                  "highs": d.probe.highs} for i, d in enumerate(ring)]
    if not ring:
        split_line, split_warn = "Pick devices first.", False
    elif halda:
        split_warn = not ring[0].probe.highs
        split_line = (f"Halda runs on rank 0 when the ring starts: it measures every device and picks the split, "
                      f"and may leave slow devices out. Rank 0 ({ring[0].label}) "
                      + ("has prima.cpp built with HiGHS, which Halda needs." if not split_warn
                         else "doesn't have HiGHS: move a device built with HiGHS to rank 0, or set the split by hand."))
    elif any(w < 1 for w in windows):
        split_line, split_warn = "Every device needs at least 1 layer.", True
    else:
        split_line, split_warn = (f"--layer-window {','.join(map(str, windows))}: {per_round} layers per round. "
                                  "If the model has more layers than that, the ring goes round more than once."), False
    members = c.members(ring)
    settings = c.settings()
    commands = []
    for i, d in enumerate(ring):
        ssh = f"ssh {d.user}@{d.host}" + (f" -p {d.port}" if d.port != 22 else "")
        commands.append(f"# rank {i}, {d.label}\n{ssh}\n" + ring_lib.display_command(members, i, settings))
    problem = c.start_problems()

    # ---- the running ring ----
    member_rows = []
    for i, m in enumerate(rs["members"]):
        n = 4 if i == 0 and status != "benchmark" else 3
        stage = 4 if running else m["stage"]
        if m["pid"] and stage < 2:
            stage = 2
        stage = max(stage, 1 if status in ("starting", "benchmark") else 0)
        checks = []
        for k, text in enumerate(CHECKS[:n]):
            label = text + (f" ({m['window']})" if k == 2 and m["window"] else "")
            checks.append({"text": label, "state": "done" if stage > k else ("now" if stage == k else "todo")})
        if m.get("left_out"):  # Halda gave it no layers; the ring runs without it
            checks = checks[:2] + [{"text": "left out by Halda (no layers)", "state": "todo"}]
            member_rows.append({"rank": i, "label": m["label"], "checks": checks, "error": "", "status": "Left out"})
            continue
        ready = stage >= n
        member_rows.append({"rank": i, "label": m["label"], "checks": checks, "error": m["error"],
                            "status": "Ready" if ready else (m["error"] and "Failed" or CHECKS[min(stage, n - 1)] + "...")})
    joined = sum(1 for r in member_rows if r["status"] == "Ready")
    left_out = [r["label"] for r in member_rows if r["status"] == "Left out"]
    titles = {"idle": "Start the ring", "starting": "Starting the ring", "running": "The ring is running",
              "stopped": "The ring is stopped", "failed": "The ring failed to start", "benchmark": "Benchmark running"}
    lines = {"idle": "Nothing is running yet.",
             "starting": f"Starting prima.cpp on {len(member_rows)} devices over SSH. {joined} of {len(member_rows)} ready.",
             "running": f"{rs['settings'].model_file if rs['settings'] else ''} on {len(member_rows) - len(left_out)} devices. "
                        + (f"Halda left out {', '.join(left_out)} (it gave it no layers)." if left_out
                           else "Every device has joined."),
             "stopped": "Stopped. Start it again with the same settings.",
             "failed": rs["error"], "benchmark": c.bench["line"]}

    # ---- chat ----
    messages = []
    for m in c.chat_messages:
        if m["role"] == "user":
            messages.append({"who": "you", "meta": f"You · about {m['tokens']:,} tokens", "text": m["content"]})
        else:
            if m.get("error"):
                meta = "Error"
            elif m["first"] is None:
                meta = "Reading the prompt..."
            else:
                meta = f"{model.label} · first word after {m['first']:.1f} s"
            messages.append({"who": "model", "meta": meta, "text": m["content"] or (m.get("error") or "..."),
                             "error": bool(m.get("error"))})

    # ---- benchmark ----
    res = c.bench["result"]
    result = None
    if res:
        scale = max(ch["total_ms"] for ch in res["charts"]) or 1
        charts = [{"title": ch["title"], "rows": [{
            "label": r["label"],
            "totalPct": round(ch["total_ms"] / scale * 100, 1),
            "busyPct": round(min(100.0, r["busy_ms"] / ch["total_ms"] * 100) if ch["total_ms"] else 0, 1),
            "text": f"{r['busy_ms'] / 1000:.0f} s busy / {r['wait_ms'] / 1000:.0f} s waiting"} for r in ch["rows"]]}
            for ch in res["charts"]]
        result = {
            "headline": f"{res['off_ms'] / res['on_ms']:.2f}× faster" if res["on_ms"] else "-",
            "offText": f"{res['off_ms'] / 1000:.0f} s", "onText": f"{res['on_ms'] / 1000:.0f} s",
            "onPct": round(res["on_ms"] / res["off_ms"] * 100, 1) if res["off_ms"] else 100,
            "same": res["same"],
            "note": f"{res['tokens']:,} tokens" + (f" in {res['chunks']} chunks" if res.get("chunks") else "")
                    + f" on {len(res['charts'][0]['rows'])} devices. Times are prima.cpp's prompt eval time from rank 0's perf report."
                    + (f" Logs saved in {res['saved']}." if res.get("saved") else ""),
            "charts": charts if res["has_stages"] else [],
        }

    return {
        "version": c.version, "demo": c.demo,
        "devices": devices,
        "selectedLine": f"{len(sel)} device{'s' if len(sel) != 1 else ''} selected",
        "freeLine": (f"{gb(free)} of memory free across them" + (". Pipelining needs 2 or more." if len(sel) == 1 else ""))
                    if sel else "Select at least one ready device.",
        "canNext": bool(sel),
        "checkingAny": any(d.status == "checking" for d in c.devices),
        "addMsg": c.add_msg,
        "models": models, "modelMsg": c.model_msg,
        "ring": ring_rows,
        "portsLine": (f"prima.cpp uses ports {ring_lib.ports_line(len(ring))} between devices. "
                      "Allow them through each device's firewall.") if ring else "",
        "splitMode": c.split_mode, "splitLine": split_line, "splitWarn": split_warn,
        "bar": [{"count": w} for w in windows],
        "pipelining": c.pipelining, "chunk": c.chunk, "depth": c.depth, "ctx": c.ctx, "extraArgs": c.extra_args,
        "commands": commands,
        "setupSummary": f"{model.label} on {len(ring)} device{'s' if len(ring) != 1 else ''} · "
                        + ("Halda split" if halda else "split " + ", ".join(map(str, windows)))
                        + (f" · pipelining on, chunks of {c.chunk}" if c.pipelining else " · pipelining off"),
        "problem": problem, "canStart": not problem and status not in ("starting", "benchmark"),
        # Start stops a running ring first, so while one runs the button restarts it
        "startLabel": "Restart with these settings" if status == "running" else "Start the ring",
        "ringStatus": status, "ringTitle": titles.get(status, status), "ringLine": lines.get(status, ""),
        "members": member_rows,
        "measured": rs["measured"],
        "log": list(c.log)[-60:],
        "sidebar": {"show": status in ("running", "stopped", "failed", "benchmark", "starting"),
                    "title": titles.get(status, status),
                    "line1": f"{model.label} · {len(rs['members']) or len(ring)} devices",
                    "line2": ("Halda split " + ", ".join(map(str, rs["halda"])) if rs.get("halda") else
                              ("split " + ", ".join(map(str, rs["settings"].layer_window)) if rs["settings"] and rs["settings"].layer_window else "Halda split"))
                             + (" · pipelining on" if (rs["settings"] or settings).pipelining else " · pipelining off"),
                    "canStop": status in ("running", "starting", "benchmark"), "canRestart": status in ("stopped", "failed")},
        "chat": {"messages": messages, "busy": c.chat_busy, "msg": c.chat_msg,
                 "canSend": running and not c.chat_busy and not c.bench["busy"],
                 "line": "Paused while the benchmark restarts the ring." if c.bench["busy"] else
                         (f"Pipelining is {'on' if rs['settings'].pipelining else 'off'} for this ring." if running and rs["settings"] else
                          "Start the ring to chat.")},
        "bench": {"busy": c.bench["busy"], "line": c.bench["line"], "pct": c.bench["pct"], "msg": c.bench["msg"],
                  "canRun": running and not c.chat_busy and not c.bench["busy"], "result": result},
    }


def c_build_text():
    from .controller import BUILD_STEPS
    return BUILD_STEPS
