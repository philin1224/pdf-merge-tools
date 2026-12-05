#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
merge_pdf.py  v2.1
按文件名前 K 个字符完全一致分组，整组合并（不做两两合并）。
子命令: index -> plan -> ops(可选,多轮) -> render -> run
"""
import os, re, csv, json, shutil, zipfile, argparse, traceback, unicodedata
from pypdf import PdfReader, PdfWriter

VERSION = "2.1"
WORK = "/mnt/session/work"
OUT  = "/mnt/session/outputs"
FDB   = os.path.join(WORK, "files.json")
FPLAN = os.path.join(WORK, "plan.json")


# ---------------- 基础工具 ----------------
def load(p, d=None):
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    return d

def save(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(o, fh, ensure_ascii=False, indent=2)

def nfc(s):
    return unicodedata.normalize("NFC", s)

def stem(n):
    return nfc(os.path.splitext(n)[0])

def safe(s):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", nfc(s)).strip()
    return s or "merged"

def need_plan():
    p = load(FPLAN)
    if p is None:
        raise SystemExit("plan.json 不存在，请先执行 plan")
    return p

def db_map():
    return {f["fid"]: f for f in load(FDB, {"files": []})["files"]}


# ---------------- ① 索引：按上传顺序编号 ----------------
def cmd_index(a):
    db = load(FDB, {"files": []})
    known = {f["name"]: f for f in db["files"]}
    names = [nfc(f) for f in os.listdir(a.src) if f.lower().endswith(".pdf")]
    if a.order:
        order = [nfc(x) for x in load(a.order, [])]
        rank = {n: i for i, n in enumerate(order)}
        names.sort(key=lambda n: (rank.get(n, 10**6), n))
    else:
        names.sort()
        print("!! 未提供 order.json，当前为字典序，非上传顺序")
    nxt = len(db["files"]) + 1
    added = 0
    for n in names:
        p = os.path.join(a.src, n)
        if n in known:
            known[n]["path"] = p          # 同名视为同一文件，仅刷新路径
            continue
        try:
            r = PdfReader(p)
            if r.is_encrypted:
                r.decrypt("")
            pg = len(r.pages)
        except Exception:
            pg = -1
        db["files"].append({"fid": f"F{nxt:03d}", "name": n, "path": p,
                            "pages": pg, "batch": a.batch})
        nxt += 1; added += 1
    save(FDB, db)
    for f in db["files"]:
        print(f'{f["fid"]}\t{f["pages"]}p\t{f["name"]}')
    print(f"本次新增 {added}，累计 {len(db['files'])} 个文件")
    print("DONE")


# ---------------- ② 生成计划 ----------------
def cmd_plan(a):
    files = load(FDB, {"files": []})["files"]
    if not files:
        raise SystemExit("files.json 为空，请先执行 index")
    if a.mode == "direct":
        good = [f["fid"] for f in files if f["pages"] != -1]
        pool = [f["fid"] for f in files if f["pages"] == -1]
        groups = [{"gid": "G01", "name": a.name or "merged_all", "files": good}] if good else []
    else:
        if not a.k or a.k < 1:
            raise SystemExit("prefix 模式必须提供 -k（正整数）")
        buckets, pool = {}, []
        for f in files:                       # files 已是上传顺序
            s = stem(f["name"])
            if f["pages"] == -1 or len(s) < a.k:
                pool.append(f["fid"]); continue
            buckets.setdefault(s[:a.k], []).append(f["fid"])
        groups, gi = [], 1
        for key, fids in buckets.items():     # dict 保序 = 上传顺序
            if len(fids) >= 2:
                groups.append({"gid": f"G{gi:02d}", "name": key, "files": fids})
                gi += 1
            else:
                pool += fids
    save(FPLAN, {"mode": a.mode, "k": a.k, "groups": groups,
                 "pool": pool, "copy_pool": bool(a.copy_pool)})
    print(f"模式={a.mode} K={a.k} 分组 {len(groups)} 个，未分配 {len(pool)} 个")
    print("提示：重跑 plan 会重置此前所有手动调整")
    print("DONE")


# ---------------- ③ 手动调整 ----------------
def getg(p, gid):
    for g in p["groups"]:
        if g["gid"] == gid:
            return g
    raise SystemExit(f"无此组 {gid}")

def slots(p):
    s = {}
    for g in p["groups"]:
        for i, f in enumerate(g["files"]):
            s[f] = ("g", g["gid"], i)
    for i, f in enumerate(p["pool"]):
        s[f] = ("p", None, i)
    return s

def put(p, sl, fid):
    if sl[0] == "g":
        getg(p, sl[1])["files"][sl[2]] = fid
    else:
        p["pool"][sl[2]] = fid

def pull(p, fid):
    for g in p["groups"]:
        if fid in g["files"]:
            g["files"].remove(fid); return
    if fid in p["pool"]:
        p["pool"].remove(fid); return
    raise SystemExit(f"无此文件编号 {fid}")

def cmd_ops(a):
    p = need_plan()
    ops = load(a.file)
    if not isinstance(ops, list):
        raise SystemExit("ops.json 必须是数组")
    for op in ops:
        t = op.get("op")
        if t == "swap":
            s = slots(p)
            if op["a"] not in s or op["b"] not in s:
                raise SystemExit("swap 编号不存在")
            sa, sb = s[op["a"]], s[op["b"]]
            put(p, sa, op["b"]); put(p, sb, op["a"])
        elif t in ("move", "add"):
            fid = op["fid"]; pull(p, fid); g = getg(p, op["to"])
            pos = op.get("pos")
            i = len(g["files"]) if not pos else max(0, min(int(pos) - 1, len(g["files"])))
            g["files"].insert(i, fid)
        elif t == "remove":
            pull(p, op["fid"])
            if op["fid"] not in p["pool"]:
                p["pool"].append(op["fid"])
        elif t == "reorder":
            g = getg(p, op["gid"])
            if set(op["order"]) != set(g["files"]) or len(op["order"]) != len(g["files"]):
                raise SystemExit("reorder 成员与原组不一致")
            g["files"] = list(op["order"])
        elif t == "rename":
            getg(p, op["gid"])["name"] = op["name"]
        elif t == "newgroup":
            if not op.get("files"):
                raise SystemExit("newgroup 需要 files")
            for f in op["files"]:
                pull(p, f)
            used = {g["gid"] for g in p["groups"]}
            n = 1
            while f"G{n:02d}" in used:
                n += 1
            p["groups"].append({"gid": f"G{n:02d}",
                                "name": op.get("name", "merged"),
                                "files": list(op["files"])})
        elif t == "dissolve":
            g = getg(p, op["gid"])
            p["pool"] += g["files"]
            p["groups"].remove(g)
        elif t == "group_order":
            m = {g["gid"]: g for g in p["groups"]}
            if set(op["order"]) != set(m):
                raise SystemExit("group_order 必须包含且仅包含全部现有组")
            p["groups"] = [m[x] for x in op["order"]]
        elif t == "copy_pool":
            p["copy_pool"] = bool(op["value"])
        else:
            raise SystemExit(f"未知 op: {t}")
        print("OK", json.dumps(op, ensure_ascii=False))
    save(FPLAN, p)
    print("计划已更新，请执行 render 重新确认")
    print("DONE")


# ---------------- 输出名：严格取前 K 字符 / 或用户改名 ----------------
def outnames(p):
    used, res = set(), {}
    for g in p["groups"]:
        base = safe(g["name"]) or f"merged_{g['gid']}"
        n, i = base, 1
        while n.lower() in used:
            n = f"{base}_{i}"; i += 1
        used.add(n.lower())
        res[g["gid"]] = n + ".pdf"
    return res


# ---------------- ④ 渲染确认表 ----------------
def cmd_render(a):
    p = need_plan(); db = db_map(); nm = outnames(p)
    os.makedirs(a.out, exist_ok=True)
    L = [f"# 合并计划  (模式={p['mode']}  K={p['k']}  脚本v{VERSION})", "",
         "| 组号 | 输出文件名 | 合并顺序（编号 文件名 页数） | 合计页 |",
         "|---|---|---|---|"]
    rows = []
    for g in p["groups"]:
        items = [db[f] for f in g["files"] if f in db]
        if not items:
            continue
        seq = " → ".join(f'{f["fid"]} {f["name"]} ({f["pages"]}p)' for f in items)
        tot = sum(max(f["pages"], 0) for f in items)
        L.append(f'| {g["gid"]} | {nm[g["gid"]]} | {seq} | {tot} |')
        rows.append([g["gid"], nm[g["gid"]], tot,
                     " | ".join(f'{f["fid"]}:{f["name"]}' for f in items)])
    L += ["", "## 未分配池（不参与合并）", "",
          "| 编号 | 文件名 | 页数 | 原因 |", "|---|---|---|---|"]
    for fid in p["pool"]:
        if fid not in db:
            continue
        f = db[fid]
        if f["pages"] == -1:
            why = "页数读取失败/加密/损坏"
        elif p["k"] and len(stem(f["name"])) < p["k"]:
            why = f"文件名不足 {p['k']} 字符"
        else:
            why = "无同前缀伙伴（落单）"
        L.append(f'| {fid} | {f["name"]} | {f["pages"]} | {why} |')
        rows.append(["-", f["name"], f["pages"], f'{fid}:{f["name"]}', "POOL"])
    L += ["", f'未分配池处理方式：{"原样复制到输出" if p.get("copy_pool") else "不输出"}',
          "", "> 确认无误请回复「执行」；需调整请直说，例如：",
          "> 「F003 和 F007 互换」「把 F005 移到 G02 第1位」「把 F009 加入 G02 末尾」",
          "> 「把 F005 从 G02 移出」「G02 顺序改为 F004,F003」「G02 输出名改为 XXX」",
          "> 「用 F011,F012 新建组名为 XXX」「解散 G03」「落单的原样输出」"]
    txt = "\n".join(L)
    with open(os.path.join(a.out, "plan.md"), "w", encoding="utf-8") as fh:
        fh.write(txt)
    with open(os.path.join(a.out, "plan.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["组号", "输出文件名", "合计页数", "成员(有序)", "状态"])
        w.writerows(rows)
    print(txt)
    print("DONE")


# ---------------- ⑤ 执行 ----------------
def cmd_run(a):
    if not a.confirm:
        raise SystemExit("未确认：run 需要 --confirm，且必须先取得用户明确「执行」指令")
    p = need_plan(); db = db_map(); nm = outnames(p)
    if not any(g["files"] for g in p["groups"]):
        raise SystemExit("计划中没有任何可合并的组")
    os.makedirs(a.out, exist_ok=True)
    rows, ok, bad, warn = [], 0, [], []
    for g in p["groups"]:
        fids = [f for f in g["files"] if f in db]
        if not fids:
            continue
        tgt = os.path.join(a.out, nm[g["gid"]])
        expect = sum(max(db[f]["pages"], 0) for f in fids)
        try:
            w = PdfWriter()
            for fid in fids:
                f = db[fid]
                r = PdfReader(f["path"])
                if r.is_encrypted:
                    r.decrypt("")
                st = len(w.pages)
                w.append(r)
                w.add_outline_item(stem(f["name"]), st)
            with open(tgt, "wb") as fh:
                w.write(fh)
            actual = len(PdfReader(tgt).pages)
            ok += 1
            note = "OK"
            if expect != actual:
                note = f"PAGE_MISMATCH expect={expect} actual={actual}"
                warn.append(f'{g["gid"]}: 期望{expect}页 实际{actual}页')
            rows.append([g["gid"], nm[g["gid"]], actual,
                         " | ".join(f'{x}:{db[x]["name"]}' for x in fids), note])
            print(f'[完成] {g["gid"]} -> {nm[g["gid"]]} ({actual}p) {note}', flush=True)
        except Exception as e:
            bad.append(f'{g["gid"]}: {e}')
            rows.append([g["gid"], nm[g["gid"]], 0,
                         " | ".join(f'{x}:{db[x]["name"]}' for x in fids), f"FAIL {e}"])
            print(f'[失败] {g["gid"]} {e}', flush=True)

    if p.get("copy_pool"):
        for fid in p["pool"]:
            if fid not in db:
                continue
            f = db[fid]
            if f["pages"] == -1:
                continue
            dst = os.path.join(a.out, f["name"])
            b, i = stem(f["name"]), 1
            while os.path.exists(dst):
                dst = os.path.join(a.out, f"{b}_{i}.pdf"); i += 1
            shutil.copy2(f["path"], dst)
            rows.append(["-", os.path.basename(dst), f["pages"],
                         f'{fid}:{f["name"]}', "COPY"])
            print(f'[原样输出] {os.path.basename(dst)}', flush=True)

    with open(os.path.join(a.out, "manifest.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["组号", "输出文件", "页数", "来源(有序)", "状态"])
        w.writerows(rows)
    if ok > 1:
        zp = os.path.join(a.out, "merged_all.zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(os.listdir(a.out)):
                if f.lower().endswith(".pdf"):
                    z.write(os.path.join(a.out, f), f)
            z.write(os.path.join(a.out, "manifest.csv"), "manifest.csv")
        print("ZIP:", zp)
    print(f"\n输出 {ok} 个，失败 {len(bad)}，页数异常 {len(warn)}")
    for b in bad:  print("  失败:", b)
    for w_ in warn: print("  页数异常:", w_)
    print("DONE")


# ---------------- 状态查询 ----------------
def cmd_status(a):
    db = load(FDB, {"files": []})["files"]
    print(f"脚本 v{VERSION}；已索引 {len(db)} 个文件")
    for f in db:
        print(f'{f["fid"]}\t{f["pages"]}p\tbatch{f["batch"]}\t{f["name"]}')
    p = load(FPLAN)
    if p:
        print(f'计划: 模式={p["mode"]} K={p["k"]} 组数={len(p["groups"])} 未分配={len(p["pool"])}')
    else:
        print("计划: 尚未生成")
    print("DONE")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=f"PDF 前缀分组合并 v{VERSION}")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("index", help="扫描并按上传顺序编号")
    s.add_argument("--src", required=True)
    s.add_argument("--order", help="order.json：文件名字符串数组，代表上传顺序")
    s.add_argument("--batch", type=int, default=1)

    s = sub.add_parser("plan", help="生成合并计划")
    s.add_argument("--mode", choices=["direct", "prefix"], required=True)
    s.add_argument("-k", type=int, help="前 K 个字符完全一致")
    s.add_argument("--name", help="direct 模式输出名")
    s.add_argument("--copy-pool", action="store_true", help="未分配池原样输出")

    s = sub.add_parser("ops", help="按 ops.json 手动调整计划")
    s.add_argument("--file", required=True)

    s = sub.add_parser("render", help="渲染 plan.md / plan.csv")
    s.add_argument("--out", default=OUT)

    s = sub.add_parser("run", help="执行合并（需 --confirm）")
    s.add_argument("--out", default=OUT)
    s.add_argument("--confirm", action="store_true")

    sub.add_parser("status", help="查看索引与计划状态")

    a = ap.parse_args()
    fn = {"index": cmd_index, "plan": cmd_plan, "ops": cmd_ops,
          "render": cmd_render, "run": cmd_run, "status": cmd_status}[a.cmd]
    try:
        fn(a)
    except SystemExit as e:
        print("ERROR:", e); print("DONE_WITH_ERROR")
    except Exception:
        traceback.print_exc(); print("DONE_WITH_ERROR")
