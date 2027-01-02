"""Hamilton STAR용 PyLabRobot 스크립트를 기록 전용 백엔드로 돌리고, Flex 판과 같은 배양 상태 모델로 재생한다.
- 진짜: PyLabRobot이 받아들인 동작 순서(팁 집기·흡인·분주, 두 채널 동시)와 덱 위 좌표
- 추정: 시간. Flex 판과 같은 식(이동 1.2 s + 거리/350 mm/s, 부피/유속 + 0.4 s, 팁 집기 3.5 s, 되돌리기 3 s)을 써서 채널 수 차이만 드러나게 했다. STAR의 실제 속도가 아니다.
- 화면의 덱 배치는 도식이다(실제 STAR는 레일에 캐리어를 꽂는 방식).
"""
import asyncio, contextlib, io, json, math, pathlib, sys
from pylabrobot.liquid_handling.backends import LiquidHandlerChatterboxBackend
sys.path.insert(0, str(pathlib.Path(__file__).parent / "hamilton"))
import media_change_star, cluster_passage_star, single_passage_star

HERE = pathlib.Path(__file__).parent
THR = dict(dry_warn=60, dry_bad=180, out_warn=15 * 60, out_bad=30 * 60)
SLOT = {"plate1": "D1", "plate2": "D2", "plate3": "C1", "plate4": "C2", "media": "B2", "waste": "B3", "tips": "D3", "new_plate": "B1", "edta": "A2", "tryple": "A2", "dpbs": "A1"}
COLX, ROWY = {"1": 0, "2": 164, "3": 328}, {"D": 0, "C": 107, "B": 214, "A": 321}


class Recorder(LiquidHandlerChatterboxBackend):
    def __init__(self):
        super().__init__(num_channels=8); self.log = []
    def note(self, text):
        self.log.append(("phase", text, None))
    def wait(self, sec, text):
        self.log.append(("wait", (sec, text), None))
    async def pick_up_tips(self, ops, use_channels, **kw):
        self.log.append(("pick", [o.resource for o in ops], tuple(use_channels))); await super().pick_up_tips(ops, use_channels, **kw)
    async def drop_tips(self, ops, use_channels, **kw):
        self.log.append(("return", [o.resource for o in ops], tuple(use_channels))); await super().drop_tips(ops, use_channels, **kw)
    async def aspirate(self, ops, use_channels, **kw):
        self.log.append(("asp", [(o.resource, o.volume, o.flow_rate) for o in ops], tuple(use_channels))); await super().aspirate(ops, use_channels, **kw)
    async def dispense(self, ops, use_channels, **kw):
        self.log.append(("disp", [(o.resource, o.volume, o.flow_rate) for o in ops], tuple(use_channels))); await super().dispense(ops, use_channels, **kw)


def run(sc):
    be = Recorder(); CL = sc.get("mode") == "cluster"; SG = sc.get("mode") == "single"; DN = "EDTA" if CL else "TrypLE"
    proto = cluster_passage_star if CL else single_passage_star if SG else media_change_star
    with contextlib.redirect_stdout(io.StringIO()):
        asyncio.run(proto.run(be, **{k: v for k, v in sc.items() if k not in ("id", "title", "mode", "media_stock_ml", "window", "target_min")}))
    lab, pos_cache = {}, {}

    def lw_of(res):                                    # well·팁 자리 → (labware 이름, well 이름, 도식 좌표)
        parent = res.parent
        nm, wn = parent.name, parent.get_child_identifier(res) if hasattr(parent, "get_child_identifier") else res.name.split("_")[-1]
        if nm not in lab:
            slot = SLOT[nm]; ox, oy = COLX[slot[1]], ROWY[slot[0]]
            ws = []
            for c in parent.children:
                cn = parent.get_child_identifier(c); ctr = c.get_location_wrt(parent) ; sx, sy = c.get_size_x(), c.get_size_y()
                x, y = ox + ctr.x + sx / 2, oy + ctr.y + sy / 2
                tip = "tip" in nm
                ws.append(dict(n=cn, x=round(x, 1), y=round(y, 1), d=None if nm in ("media", "waste", "dpbs") else round(min(sx, sy), 1), l=round(sx, 1), w=round(sy, 1)))
                pos_cache[(nm, cn)] = (x, y)
            lab[nm] = dict(name="tips D3" if nm == "tips" else nm, load="tiprack" if nm == "tips" else nm, slot=slot, wells=ws)
        return nm, wn, pos_cache[(nm, wn)]

    wells, stock = {}, {"media": sc.get("media_stock_ml", 120) * 1000.0, "waste": 0.0, "edta": 14000.0, "tryple": 5000.0, "dpbs": 20000.0}
    def W(nm, wn):
        cells = nm != "new_plate"
        return wells.setdefault((nm, wn), dict(vol=2000.0 if cells else 0.0, media=2000.0 if cells else 0.0, tr=0.0, dpbs=0.0, cells=cells, sus=0.0, dry_since=None, dry_max=0.0, edta_at=None, neutral_at=None, left_at=None))
    t, pos, events, issues, seen, phase, tips_used, tip = 0.0, (350.0, 350.0), [], [], set(), "", 0, None
    parked = {}

    def issue(level, code, text, key=None):
        if (code, key) in seen: return
        seen.add((code, key)); issues.append(dict(t=round(t, 1), level=level, code=code, text=text))
    def move(p):
        nonlocal t, pos
        t += 1.2 + math.hypot(p[0] - pos[0], p[1] - pos[1]) / 350.0; pos = p
    def tipd():
        return None if tip is None else dict(v=round(tip["vol"]), c=tip["main"], dirty=bool(tip["contact"]))
    def ev(kind, text, nm=None, wn=None, xy=None, extra=None):
        e = dict(t=round(t, 2), k=kind, x=round((xy or pos)[0], 1), y=round((xy or pos)[1], 1), text=text, ph=phase, tip=tipd())
        if nm:
            e["lw"], e["w"] = ("tips D3" if nm == "tips" else nm), wn
            if (nm, wn) in wells:
                s = wells[(nm, wn)]; e["s"] = dict(v=round(s["vol"]), m=round(s["media"]), d=round(s["dpbs"]), tr=round(s["tr"]), att=s["cells"] and s["neutral_at"] is None, sus=round(s["sus"]))
            if nm in stock: e["stock"] = round(stock[nm])
        if extra: e.update(extra)
        events.append(e)
    def dry(s, key):
        if not s["cells"]: return                      # 세포가 붙어 있는 well만 본다
        if s["neutral_at"] is not None and s["dry_since"] is None: return
        if s["vol"] < 50:
            if s["dry_since"] is None and s["neutral_at"] is None: s["dry_since"] = t
        elif s["dry_since"] is not None:
            dur = t - s["dry_since"]; s["dry_max"] = max(s["dry_max"], dur); s["dry_since"] = None
            if dur > THR["dry_bad"]: issue("bad", "dry", f"{key[0]} {key[1]}: 세포가 액체 없이 {dur:.0f}초 있었음 (가정 기준 {THR['dry_bad']}초 초과)", key)
            elif dur > THR["dry_warn"]: issue("warn", "dry", f"{key[0]} {key[1]}: 세포가 액체 없이 {dur:.0f}초 있었음 (가정 기준 {THR['dry_warn']}초 초과)", key)

    held = {}                                          # 채널 묶음마다 들고 있는 팁 (여러 쌍을 동시에 들 수 있다)
    for kind, data, chs in be.log:
        if kind == "phase":
            phase = data; ev("phase", phase); continue
        if kind == "wait":
            ev("wait", f"기다림 {data[0] / 60:.1f}분 ({data[1]})", extra=dict(dur=round(data[0], 1))); t += data[0]; ev("waitend", "기다림 끝"); continue
        if kind in ("pick", "return"):
            locs = [lw_of(r) for r in data]; mid = (sum(l[2][0] for l in locs) / len(locs), sum(l[2][1] for l in locs) / len(locs))
            move(mid); t += 3.5 if kind == "pick" else 3.0
            key = tuple((l[0], l[1]) for l in locs)
            if kind == "return" and len(locs) > 2:             # return_tips(): 들고 있던 쌍을 모두 제자리에
                for ch2, tp in list(held.items()): parked[tp["home"]] = tp
                held.clear(); tip = None
                for nm, wn, _ in locs: ev(kind, "팁 제자리에 " + wn, nm, wn, mid)
                continue
            if kind == "pick":
                if key in parked: tip = parked.pop(key)
                else: tip = dict(vol=0.0, main="", contact=set(), home=key); tips_used += len(locs)
                held[chs] = tip
            else:
                tip = held.pop(chs)
            for nm, wn, _ in locs:
                ev(kind, ("팁 2개 집기 " if kind == "pick" else "팁 2개 제자리에 ") + wn, nm, wn, mid)
            if kind == "return":
                parked[tip["home"]] = tip; tip = None
            continue
        tip = held[chs]
        locs = [lw_of(r) for r, _, _ in data]; vol = data[0][1]; flow = data[0][2] or 250.0
        mid = (sum(l[2][0] for l in locs) / len(locs), sum(l[2][1] for l in locs) / len(locs))
        move(mid); t += vol / flow + 0.4                               # 두 채널이 동시에 움직이므로 시간은 한 번만 든다
        for nm, wn, _ in locs:
            if nm in stock:
                if kind == "asp":
                    if stock[nm] < vol: issue("bad", "stock", f"{nm} 부족: {vol:.0f} µL를 뽑아야 하는데 {stock[nm]:.0f} µL 남음", nm)
                    stock[nm] -= min(vol, stock[nm]); tip["main"] = "tryple" if nm in ("edta", "tryple") else nm
                else:
                    stock[nm] += vol
            else:
                s = W(nm, wn); key = (nm, wn)
                if kind == "asp":
                    other = {p for p, _ in tip["contact"]} - {nm}
                    if other: issue("bad", "xplate", f"{nm} {wn}: {', '.join(sorted(other))}에 들어갔던 팁이 들어옴 (plate 간 교차 오염)", key)
                    tip["contact"].add(key); f = min(1.0, vol / s["vol"]) if s["vol"] > 0 else 0.0
                    tip["from"] = tip.get("from", set()) | {key}; tip["load"] = {k: s[k] * f for k in ("media", "tr", "dpbs", "sus")}; tip["loadvol"] = vol
                    for k in ("media", "tr", "dpbs", "sus"): s[k] *= 1 - f
                    s["vol"] = max(0.0, s["vol"] - vol)
                    tip["main"] = "cells" if s["neutral_at"] is not None else "waste"
                    dry(s, key)
                else:
                    src_kind = tip["main"]
                    if src_kind == "tryple":
                        s["tr"] += vol
                        if s["cells"] and s["edta_at"] is None: s["edta_at"] = t
                    elif src_kind == "dpbs":
                        s["dpbs"] += vol
                    elif src_kind == "media":
                        s["media"] += vol
                        if s["edta_at"] is not None and s["neutral_at"] is None and vol >= 500:
                            s["neutral_at"] = t; s["sus"] = 1.0          # 세포가 떨어져 현탁액이 됨(well 전체를 1로 둠)
                    else:                                                # well에서 뜬 액체: 조성 그대로 옮긴다
                        g = min(1.0, vol / tip["loadvol"]) if tip.get("loadvol") else 0.0
                        for k in ("media", "tr", "dpbs", "sus"): s[k] += tip["load"][k] * g
                        if nm == "new_plate":
                            for k2 in tip.get("from", ()):
                                if k2[0] == "plate1" and wells[k2]["left_at"] is None: wells[k2]["left_at"] = t
                    s["vol"] += vol; dry(s, key)
            ev(kind, f"{nm} {wn} {'에서' if kind == 'asp' else '에'} {vol:.0f} µL × 2채널", nm, wn, mid)
        if tip: tip["vol"] = vol if kind == "asp" else 0.0
    for key, s in wells.items():
        if s["dry_since"] is not None:
            s["dry_max"] = max(s["dry_max"], t - s["dry_since"]); issue("bad", "dry", f"{key[0]} {key[1]}: 끝날 때까지 배지가 다시 들어가지 않음", key)
    if t > THR["out_bad"]: issue("bad", "out", f"plate가 인큐베이터 밖에 {t / 60:.0f}분 있음 (가정 기준 30분 초과)")
    elif t > THR["out_warn"]: issue("warn", "out", f"plate가 인큐베이터 밖에 {t / 60:.0f}분 있음 (가정 기준 15분 초과)")
    ex = [s["neutral_at"] - s["edta_at"] for s in wells.values() if s["neutral_at"] is not None]
    seeds = []
    if (CL or SG) and ex:
        lo, hi = sc.get("window", (2, 5))
        for key, s in wells.items():
            if s["neutral_at"] is not None and not lo * 60 <= s["neutral_at"] - s["edta_at"] <= hi * 60:
                issue("warn", "tryple", f"{key[0]} {key[1]}: {DN}에 {(s['neutral_at'] - s['edta_at']) / 60:.1f}분 ({'프로토콜 창' if CL else '목표 5분 ± 1분,'} {lo}~{hi}분 밖)", key)
        rp = [(s["left_at"] or t) - s["neutral_at"] for s in wells.values() if s["neutral_at"] is not None]
        nw = {k: s for k, s in wells.items() if k[0] == "new_plate" and s["vol"] > 0}
        cells0 = 8.0e6 / 55.0 * 9.5                    # build.py와 같은 가정: 100 mm dish D7 8.0e6 → 6-well 한 칸
        seeds = [dict(w=k[1], cells=0 if CL else round(s["sus"] * cells0, -3), dens=0 if CL else round(s["sus"] * cells0 / 9.5, -2), tryple_pct=round(100 * s["tr"] / s["vol"], 1)) for k, s in nw.items()]
        if CL:
            issue("warn" if max(rp) > 120 else "info", "replate", f"배지를 넣은 뒤 새 plate로 옮길 때까지 최대 {max(rp):.0f}초 (가정 기준 120초)")
            issue("info", "contact", f"EDTA 접촉 {min(ex) / 60:.1f}~{max(ex) / 60:.1f}분(첫 헹굼부터 셈). 두 채널이 한 열을 동시에 처리하므로 같은 열의 두 well은 접촉 시간이 같음. 중화·원심분리·계수 없음, 1:6 분할")
        else:
            issue("info", "rt", "TrypLE 반응을 덱 위(실온)에서 기다림. 37°C가 필요하면 인큐베이터나 가열 모듈로 옮기는 단계가 있어야 함")
            issue("info", "dil", f"TrypLE을 버리지 않는 방식(희석 계대). 묽힌 뒤 10분 안에 원심분리로 버리는 실무 기준과는 다른 공정. 묽힌 뒤 well을 떠날 때까지 최대 {max(rp):.0f}초 (1채널 판은 4.3~5.7분)")
            issue("info", "contact", f"TrypLE 노출 {min(ex) / 60:.1f}~{max(ex) / 60:.1f}분. 새 well의 TrypLE 잔량 {max(x['tryple_pct'] for x in seeds):.1f}%(다음 배지 교체까지). 예상 파종 밀도 {min(x['dens'] for x in seeds):,.0f}~{max(x['dens'] for x in seeds):,.0f} cells/cm² (가정: 세포가 전부 떨어지고 고르게 섞임, 계수 없음)")
    issue("info", "model", "시간은 Flex 판과 같은 식으로 추정해 채널 수 차이만 본 것. STAR의 실제 속도가 아님. 덱 배치는 도식")
    summary = dict(dur=math.ceil(t), tips=tips_used, media_left=round(stock["media"]), bad=sum(i["level"] == "bad" for i in issues), warn=sum(i["level"] == "warn" for i in issues),
                   dry_max=round(max(s["dry_max"] for s in wells.values())), tryple=[round(x) for x in ex], dissoc=DN, seeds=[] if CL else seeds, ex=ex)
    for i in issues: i["t"] = min(i["t"], math.floor(t))
    code = (HERE / ("hamilton/cluster_passage_star.py" if CL else "hamilton/single_passage_star.py" if SG else "hamilton/media_change_star.py")).read_text(encoding="utf-8")
    return dict(id=sc["id"], title=sc["title"], params=dict(mode="passage_cluster" if CL else "passage" if SG else "media_change", media_stock_ml=sc.get("media_stock_ml", 120), n_plates=sc["n_plates"]), labware=list(lab.values()), events=events, issues=issues, summary=summary, failed=False, code=code)


SCENARIOS = [
    dict(id="star_mc1", title="Hamilton STAR 2채널 · 배지 교체 · plate 1개 · 한 열씩", n_plates=1, order="column"),
    dict(id="star_mc4", title="Hamilton STAR 2채널 · 배지 교체 · plate 4개 · 한 열씩", n_plates=4, order="column"),
    dict(id="star_mc4_batch", title="Hamilton STAR 2채널 · 배지 교체 · plate 4개 · 전부 빼고 나서 넣기", n_plates=4, order="batch"),
    dict(id="star_pc", title="Hamilton STAR 8채널 · cluster 계대 (EDTA, 원심분리 없음) · 6 well, 한 열씩 · 팁 교체 없음", mode="cluster", n_plates=1, order="column", target_min=4, window=(2, 5)),
    dict(id="star_ps", title="Hamilton STAR 8채널 · single cell 계대 (TrypLE 희석, 원심분리 없음) · 6 well, 한 열씩 · 팁 교체 없음", mode="single", n_plates=1, order="column", target_min=5, window=(4, 6)),
]

if __name__ == "__main__":
    p = HERE / "out/scenarios.json"; d = json.loads(p.read_text(encoding="utf-8"))
    d["scenarios"] = [s for s in d["scenarios"] if not s["id"].startswith("star_")]
    flex = {s["id"]: s["summary"] for s in d["scenarios"]}
    for sc in SCENARIOS:
        if sc.get("mode") in ("cluster", "single"):   # 1차: 대기 없이 돌려 EDTA 주기(D)와 수확 주기(H)를 얻고, 2차: 접촉 시간이 목표가 되도록 대기를 정한다
            r0 = run(sc); ws = [e for e in r0["events"] if e["k"] == "disp" and e.get("lw") == "plate1"]
            first = lambda w, pred: next(e["t"] for e in ws if e["w"] == w and pred(e))
            D = first("A2", lambda e: e["s"]["tr"] > 0) - first("A1", lambda e: e["s"]["tr"] > 0)
            H = first("A2", lambda e: e["s"]["sus"] > 0) - first("A1", lambda e: e["s"]["sus"] > 0)
            sc = {**sc, "pad_e": round(max(0.0, H - D), 1), "pad_h": round(max(0.0, D - H), 1)}
            sc = {**sc, "wait_s": round(max(0.0, sc["target_min"] * 60 - min(run({k: v for k, v in sc.items() if k != "target_min"})["summary"]["ex"])), 1)}
            sc = {k: v for k, v in sc.items() if k != "target_min"}
        r = run(sc); r["summary"].pop("ex", None); d["scenarios"].append(r); m = r["summary"]
        print(f"{r['id']:15s} {m['dur'] / 60:5.1f}분 팁 {m['tips']:2d} 최대건조 {m['dry_max']:3d}s bad{m['bad']} warn{m['warn']} 이벤트 {len(r['events'])}")
    for a, b in (("mc1", "star_mc1"), ("mc4_well", "star_mc4"), ("mc4_batch", "star_mc4_batch")):
        s = next(x["summary"] for x in d["scenarios"] if x["id"] == b)
        print(f"  {a}: Flex {flex[a]['dur'] / 60:.1f}분 건조 {flex[a]['dry_max']}s → STAR {s['dur'] / 60:.1f}분 건조 {s['dry_max']}s")
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
