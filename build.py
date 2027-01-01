"""프로토콜을 Opentrons 시뮬레이터로 돌리고, 그 실행 기록 위에 배양 상태 모델을 얹어 문제를 찾는다.
- 기계 동작(팁, 흡인·분주, 위치, 순서): opentrons.simulate 의 실제 실행 기록
- 시간: 추정 (이동 = 1.2 s + 거리/350 mm/s, 흡인·분주 = 부피/유속 + 0.4 s, 팁 집기 3.5 s, 버리기 2.5 s)
- 세포에 미치는 영향 기준(THR): 문헌 값이 아니라 가정값. 연구자가 고쳐야 한다.
"""
from measure import demo_wells
from production import detach_decision, seeding_plan, RULES
import json, re, math, sys, io, contextlib, traceback, pathlib
import opentrons.simulate as sim

HERE = pathlib.Path(__file__).parent
COMMON = (HERE / "protocols/ipsc_common.py").read_text(encoding="utf-8")
FLOW = 716.0                                  # flex_1channel_1000 기본 유속 µL/s
ENVP = dict(temp=37.0, co2=5.0, deck=22.0, tau_min=10)   # 사람 iPSC 배양 기준. tau_min(식는 속도)은 가정
THR = dict(dil_bad=600, dry_warn=60, dry_bad=180, out_warn=15 * 60, out_bad=30 * 60, shear_flow=250, replate_warn=120, tryple_over_warn=60, tryple_over_bad=300, tryple_spread_warn=60, carry_warn=0.25)
AREA6 = 9.5                                   # 6-well 한 칸 면적 cm²
CELLS_PER_CM2_D7 = 8.0e6 / 55.0               # 가정(배양 경험값): 100 mm dish에서 D7 약 8.0e6

BASE = dict(media_ul=2000, dpbs_ul=1000, tryple_ul=500, neutral_ul=1500, mix_n=5, tryple_min=5, seed_ul=275, seed_media_ul=2000, n_wells=6, tips="separate", media_stock_ml=120)
SCENARIOS = [
    dict(id="mc1", title="배지 교체 · plate 1개 · well마다", mode="media_change", n_plates=1, order="well"),
    dict(id="mc4_batch", title="배지 교체 · plate 4개 · 전부 빼고 나서 넣기", mode="media_change", n_plates=4, order="batch"),
    dict(id="mc4_plate", title="배지 교체 · plate 4개 · plate마다", mode="media_change", n_plates=4, order="plate"),
    dict(id="mc4_well", title="배지 교체 · plate 4개 · well마다", mode="media_change", n_plates=4, order="well"),
    dict(id="mc4_short", title="배지 교체 · plate 4개 · 배지 30 mL만 준비", mode="media_change", n_plates=4, order="well", media_stock_ml=30),
    dict(id="ps_naive", title="계대 · 6 well · 팁 하나로 전부, 한꺼번에 TrypLE", mode="passage", n_plates=1, order="batch", tips="shared"),
    dict(id="ps_batch", title="계대 · 6 well · 팁 분리, 한꺼번에 TrypLE", mode="passage", n_plates=1, order="batch"),
    dict(id="ps_well", title="계대 · 6 well · 팁 분리, well 하나씩 끝까지", mode="passage", n_plates=1, order="well"),
    dict(id="ps_paced", title="계대 · 6 well · 넣은 간격 그대로 중화 (노출 시간 맞추기)", mode="passage", n_plates=1, order="paced"),
    dict(id="ps_spin", title="계대 · 원심분리 방식 (로봇 수확 → 사람이 원심분리·계수 → 로봇 파종)", mode="passage_spin", n_plates=1, order="well",
         tryple_incub_min=5, resus_ul=6000, spin_recovery=0.9, spin_min=15),
    dict(id="ps_spin_paced", title="계대 · 원심분리 방식 · 노출 시간 맞추기 (인큐베이터 시간과 중화 간격 보정)", mode="passage_spin", n_plates=1, order="well",
         tryple_incub_min=5, resus_ul=6000, spin_recovery=0.9, spin_min=15, pace=True),
    dict(id="ps_spin_seq6", title="계대 · 원심분리 방식 · well마다 묽히고 바로 수거 · 6 well 한 번에", mode="passage_spin", n_plates=1, order="well",
         tryple_incub_min=5, resus_ul=6000, spin_recovery=0.9, spin_min=15, pace=True, harvest="seq"),
    dict(id="ps_spin_seq3", title="계대 · 원심분리 방식 · well마다 묽히고 바로 수거 · 3 well 한 묶음", mode="passage_spin", n_plates=1, order="well", n_wells=3,
         tryple_incub_min=5, resus_ul=3000, spin_recovery=0.9, spin_min=15, pace=True, harvest="seq"),
    dict(id="pc_6", title="cluster 계대 (EDTA, 원심분리 없음) · 6 well 한 번에", mode="passage_cluster", n_plates=1, order="well", dissoc_name="EDTA",
         tryple_ul=1000, neutral_ul=2000, seed_ul=333, mix_n=2, tryple_min=4, dissoc_window=[2, 5], dissoc_stock_ml=14),
    dict(id="pc_3", title="cluster 계대 (EDTA, 원심분리 없음) · 3 well씩 두 번", mode="passage_cluster", n_plates=1, order="well", dissoc_name="EDTA", group=3,
         tryple_ul=1000, neutral_ul=2000, seed_ul=333, mix_n=2, tryple_min=4, dissoc_window=[2, 5], dissoc_stock_ml=14),
    dict(id="ps_meas", title="계대 · 측정값으로 판단 + 분석 시료 채취", mode="passage", n_plates=1, order="well", sample_ul=1000,
         measure=dict(qc_images=dict(A1="94Kx40_good.png", A2="80x40_bad.png", A3="83Ex40_bad.png", B1="96Bx40_good.png", B2="100Bx40_bad.png", B3="84Qx40_bad.png"), detach=dict(), count=dict())),
    dict(id="ps_meas_hard", title="계대 · 측정값으로 판단 (박리 지연, 생존율 미달)", mode="passage", n_plates=1, order="well",
         measure=dict(qc_images=dict(A1="94Kx40_good.png", A2="80x40_bad.png", A3="83Ex40_bad.png", B1="96Bx40_good.png", B2="100Bx40_bad.png", B3="84Qx40_bad.png"), detach=dict(A1=[0.80, 0.86, 0.93], A2=[0.60, 0.66, 0.70, 0.72]), count=dict(A1=(0.90, 91.0), B1=(0.95, 86.0)))),
]
STOCK = {"media": "media", "waste": "waste", "reagents": None}


def well_of(loc):
    w = loc.labware.as_well() if hasattr(loc, "labware") and not hasattr(loc, "well_name") else loc
    if not hasattr(w, "well_name"):
        return None
    return w


TARGET_DENS = 2.0e4                               # 생존 세포 기준 목표 파종 밀도 cells/cm² (가정)
QC_PREDS = str(pathlib.Path(__file__).parent / "data/colony_qc_oof_preds.csv")   # colony-qc 저장소의 교차검증 예측값에서 뽑은 표


def plan_from_measurements(P):
    """측정값(콜로니 QC 확률, 박리율, 세포 수·생존율)으로 이번 계대의 작업 계획을 정한다. 반환: (PARAMS에 더할 값, 화면에 남길 기록)"""
    m, notes, add = P["measure"], [], dict(img_min=1.5, count_min=5, detach={}, seed_ul_by_well={})
    qc = demo_wells(QC_PREDS, m["qc_images"])
    add["wells"] = [w for w in qc if qc[w]["passage"]]
    for w, q in qc.items():
        lv = {"pass": "info", "hold": "warn", "fail": "warn"}[q["verdict"]]
        notes.append((w, lv, "qc", f"plate1 {w} 콜로니 QC: {q['why']} (예시 이미지 {q['image']}, 사람이 붙인 정답은 {'양호' if q['truth'] == 'good' else '불량'})"))
    susp_ml = (P["tryple_ul"] + P["neutral_ul"]) / 1000
    for w in add["wells"]:
        fr, extra = m["detach"].get(w, [0.95]), 0
        while True:
            d = detach_decision(fr[min(extra, len(fr) - 1)], extra)
            if d["action"] != "extend":
                break
            extra += 1
        add["detach"][w] = dict(checks=extra + 1, extend_min=RULES["detach_extend_min"], action=d["action"])
        if extra or d["action"] == "hold":
            notes.append((w, "bad" if d["action"] == "hold" else "warn", "detach", f"plate1 {w} 박리 확인 {extra + 1}회: " + " → ".join(f"{x:.0%}" for x in fr[: extra + 1]) + f". {d['why']}"))
        if d["action"] == "hold":
            add["seed_ul_by_well"][w] = 0
            continue
        frac, viab = m["count"].get(w, (0.95, 95.0))
        total = CELLS_PER_CM2_D7 * AREA6 * frac
        sp = seeding_plan(total, viab, TARGET_DENS, AREA6, 1, susp_ml)
        ul = round(sp["per_vessel_ml"] * 1000) if sp["action"] == "seed" else 0
        add["seed_ul_by_well"][w] = min(1000, ul)
        notes.append((w, "info" if ul else "bad", "count", f"plate1 {w} 계수: 총 {total:.2e}개, 생존율 {viab:.0f}% → " + (f"파종 {ul} µL (생존 세포 {TARGET_DENS:,.0f} cells/cm² 목표)" if ul else sp["why"])))
    return add, notes, qc


def run_scenario(sc):
    P = {**BASE, **sc}
    DN, CL = P.get("dissoc_name", "TrypLE"), P["mode"] == "passage_cluster"
    notes, qc = [], None
    if P["mode"] == "passage_spin":            # 재부유 농도(예상)로 파종 부피 계산. 실제로는 cell counting 값으로 계산한다
        conc = CELLS_PER_CM2_D7 * AREA6 * P["n_wells"] * P["spin_recovery"] / (P["resus_ul"] / 1000)
        P = {**P, "seed_ul": round(TARGET_DENS * AREA6 / conc * 1000)}
    if P.get("measure"):
        add, notes, qc = plan_from_measurements(P)
        P = {**P, **add}
        P.pop("measure")
    src = COMMON.replace("PARAMS = {}  # build.py가 채움", "PARAMS = " + repr({k: v for k, v in P.items() if k not in ("id", "title")}))
    path = HERE / "out" / f"{sc['id']}.py"
    path.write_text(src, encoding="utf-8")
    err = None
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            runlog, _ = sim.simulate(open(path), file_name=path.name)
    except Exception as e:                    # 시뮬레이터가 거부한 프로토콜 (예: 팁 부족)
        return dict(id=sc["id"], title=sc["title"], params=P, events=[], labware=[], issues=[dict(t=0, level="bad", code="sim", text="Opentrons 시뮬레이터가 실행을 거부함: " + ((re.findall(r"detail='([^']+)'", str(e)) or [str(e)[:160]])[-1]))], summary={}, failed=True, code=src)

    # ---------- 상태 ----------
    lab = {}                                   # 이름 -> 그리기용 정보
    wells = {}                                 # (labware, well) -> 상태
    stock = {("media", "A1"): P["media_stock_ml"] * 1000.0, ("reagents", "A1"): 14000.0, ("reagents", "A12"): P.get("dissoc_stock_ml", 10) * 1000.0, ("waste", "A1"): 0.0}
    kind_of = {("media", "A1"): "media", ("reagents", "A1"): "dpbs", ("reagents", "A12"): "tryple"}
    t, pos = 0.0, (350.0, 350.0)
    tip = None
    tips_used, events, issues, seen = 0, [], [], set()
    phase = ["준비", ""]

    def issue(level, code, text, key=None):
        k = (code, key)
        if k in seen:
            return
        seen.add(k)
        issues.append(dict(t=round(t, 1), level=level, code=code, text=text))

    def reg(w):
        lw = w.parent
        nm = f"tips {lw.parent}" if "tiprack" in lw.load_name else lw.name
        if nm not in lab:
            ws = lw.wells()
            lab[nm] = dict(name=nm, load=lw.load_name, slot=str(lw.parent), wells=[dict(n=x.well_name, x=round(x.top().point.x, 1), y=round(x.top().point.y, 1), d=x.diameter, l=x.length, w=x.width) for x in ws])
        return nm

    def W(name, wn, plate=True):
        k = (name, wn)
        if k not in wells:
            cells = name.startswith("plate")
            wells[k] = dict(vol=2000.0 if cells else 0.0, comp=dict(media=2000.0 if cells else 0.0, dpbs=0.0, tryple=0.0), attached=cells, cells=CELLS_PER_CM2_D7 * AREA6 if cells else 0.0, susp=0.0,
                            dry_since=None, dry_max=0.0, tryple_at=None, tryple_s=None, neutral_at=None)
        return wells[k]

    def move(to):
        nonlocal t, pos
        d = math.hypot(to[0] - pos[0], to[1] - pos[1])
        t += 1.2 + d / 350.0
        pos = to

    def snap(kind, text, name=None, wn=None, extra=None):
        e = dict(t=round(t, 1), k=kind, x=round(pos[0], 1), y=round(pos[1], 1), text=text, ph=phase[0], tip=None if tip is None else dict(v=round(tip["vol"]), c=tip["main"], dirty=bool(tip["contact"])))
        if name:
            e["lw"], e["w"] = name, wn
            if (name, wn) in wells:
                s = wells[(name, wn)]
                e["s"] = dict(v=round(s["vol"]), m=round(s["comp"]["media"]), d=round(s["comp"]["dpbs"]), tr=round(s["comp"]["tryple"]), att=s["attached"], sus=round(s["susp"]))
            if (name, wn) in stock:
                e["stock"] = round(stock[(name, wn)])
        if extra:
            e.update(extra)
        events.append(e)

    def dry_tick(s, key):                     # 붙어 있는 세포가 액체 없이 있는 시간
        if s["attached"] and s["vol"] < 50:
            if s["dry_since"] is None:
                s["dry_since"] = t
        elif s["dry_since"] is not None:
            dur = t - s["dry_since"]
            s["dry_max"] = max(s["dry_max"], dur)
            s["dry_since"] = None
            if dur > THR["dry_bad"]:
                issue("bad", "dry", f"{key[0]} {key[1]}: 세포가 액체 없이 {dur:.0f}초 있었음 (가정 기준 {THR['dry_bad']}초 초과)", key)
            elif dur > THR["dry_warn"]:
                issue("warn", "dry", f"{key[0]} {key[1]}: 세포가 액체 없이 {dur:.0f}초 있었음 (가정 기준 {THR['dry_warn']}초 초과)", key)

    incub_s = 0.0
    spin_end = [None]
    for w_, lv, code, txt in notes:           # 측정값으로 정한 계획 (실행 전에 정해짐)
        issue(lv, code, txt, ("plate1", w_))
    for e in runlog:
        pl = e["payload"]; text = pl.get("text", "")
        if e["level"] != 0 and not (text.startswith("Dropping tip") and getattr(run_scenario, "_returning", False)):
            continue
        if text.startswith("@spin|"):
            _, wn_, resus, rec = text.split("|"); s_ = W("tubes", wn_); before = s_["susp"]
            spin_end[0] = t + (P.get("spin_c_min", 5) + P.get("spin_handle_min", 1)) * 60     # 상층액을 버리는 시각: 원심분리 5분(실무 3~5분 중 긴 쪽) + 옮기고 버리는 1분(가정)
            s_["susp"] = before * float(rec); s_["vol"] = float(resus); s_["comp"] = dict(media=float(resus), dpbs=0.0, tryple=0.0)
            issue("info", "spin", f"원심분리 후 재부유: 수거한 {before:.2e}개 중 {s_['susp']:.2e}개 회수(회수율 {float(rec):.0%} 가정), {float(resus) / 1000:.0f} mL에 {s_['susp'] / float(resus) * 1000:.2e} cells/mL. TrypLE는 상층액과 함께 제거")
            snap("note", "원심분리·재부유", "tubes", wn_); continue
        if text.startswith("@phase|"):
            _, a, b = text.split("|"); phase[0] = a + (" · " + b if b not in ("all",) else ""); snap("phase", phase[0]); continue
        if text.startswith("Picking up tip"):
            w = well_of(pl["location"]); name = reg(w); move((w.top().point.x, w.top().point.y)); t += 3.5
            key = (name, w.well_name)
            parked = getattr(run_scenario, "_parked", {})
            if key in parked:
                tip = parked.pop(key)
            else:
                tip = dict(vol=0.0, comp=dict(media=0.0, dpbs=0.0, tryple=0.0), main="", contact=set(), home=key, cells=0.0); tips_used += 1
            run_scenario._parked = parked
            snap("pick", f"팁 집기 {w.well_name}", name, w.well_name, dict(tipslot=w.well_name)); continue
        if text.startswith("Returning tip"):
            # 다음 Dropping 이벤트에서 처리
            run_scenario._returning = True; continue
        if text.startswith("Dropping tip"):
            loc = pl.get("location"); w = well_of(loc) if loc is not None else None
            if w is not None and getattr(run_scenario, "_returning", False):
                name = reg(w); move((w.top().point.x, w.top().point.y)); t += 3.0
                run_scenario._parked[(name, w.well_name)] = tip
                snap("return", f"팁 제자리 {w.well_name}", name, w.well_name, dict(tipslot=w.well_name)); tip = None
            else:
                move((430.0, 400.0)); t += 2.5; snap("drop", "팁 버리기"); tip = None
            run_scenario._returning = False; continue
        if text.startswith("Delaying"):
            dur = float(pl.get("minutes", 0)) * 60 + float(pl.get("seconds", 0))
            wl = text.split("@wait|")[1] if "@wait|" in text else (pl.get("msg") or "").replace("@wait|", "") or "TrypLE 반응"
            if "인큐베이터" in wl:
                incub_s += dur
            snap("wait", f"기다림 {dur / 60:.1f}분 ({wl})", extra=dict(dur=dur)); t += dur; snap("waitend", "기다림 끝"); continue
        if text.startswith("Aspirating") or text.startswith("Dispensing"):
            loc = pl["location"]; w = well_of(loc); name = reg(w); wn = w.well_name; key = (name, wn)
            vol = float(pl["volume"]); rate = float(pl.get("rate", 1.0)); flow = FLOW * rate
            z_from_bottom = loc.point.z - w.bottom().point.z
            in_liquid = z_from_bottom < w.depth * 0.6
            move((loc.point.x, loc.point.y)); t += vol / flow + 0.4
            is_stock = key in stock
            if text.startswith("Aspirating"):
                if is_stock:
                    if tip["contact"]:
                        issue("bad", "stock", f"세포가 든 well({', '.join(sorted(a + ' ' + b for a, b in tip['contact']))[:40]})에 들어갔던 팁이 {kind_of.get(key, name)} 통에 들어감 → 시약통 오염", (key,))
                    if stock[key] < vol:
                        issue("bad", "short", f"{kind_of.get(key, name)} 부족: {vol:.0f} µL 필요, 통에 {max(stock[key], 0):.0f} µL 남음 (이후 well은 덜 채워짐)", (key,))
                    got = max(0.0, min(vol, stock[key])); stock[key] -= got
                    k = kind_of.get(key, "media"); tip["comp"][k] += got; tip["vol"] += got; tip["main"] = k
                    snap("asp", f"{k} {got:.0f} µL 흡인", name, wn)
                else:
                    s = W(name, wn)
                    if s["attached"] and flow > THR["shear_flow"] and in_liquid:
                        issue("warn", "shear", f"{name} {wn}: 붙어 있는 세포 위에서 {flow:.0f} µL/s로 흡인 (가정 기준 {THR['shear_flow']} µL/s)", key)
                    got = min(vol, s["vol"]); f = got / s["vol"] if s["vol"] > 0 else 0
                    for k in s["comp"]:
                        mv = s["comp"][k] * f; s["comp"][k] -= mv; tip["comp"][k] += mv
                    mvc = s["susp"] * f; s["susp"] -= mvc; tip["cells"] += mvc
                    if mvc > 0 and s["neutral_at"] is not None:
                        tip["origin"] = key
                    s["vol"] -= got; tip["vol"] += got; tip["main"] = max(tip["comp"], key=tip["comp"].get)
                    other = {c for c in tip["contact"] if c[0] != name and c[0].startswith("plate") and name.startswith("plate")}
                    if other:
                        issue("bad", "cross", f"{sorted(other)[0][0]}에 들어갔던 팁이 {name}에 들어감 → plate 간 교차 오염", (name,))
                    tip["contact"].add(key); dry_tick(s, key)
                    snap("asp", f"{name} {wn}에서 {got:.0f} µL 흡인", name, wn)
            else:
                out = min(vol, tip["vol"]); f = out / tip["vol"] if tip["vol"] > 0 else 0
                moved = {k: tip["comp"][k] * f for k in tip["comp"]}; mvc = tip["cells"] * f
                for k in moved:
                    tip["comp"][k] -= moved[k]
                tip["cells"] -= mvc; tip["vol"] -= out
                if is_stock:
                    stock[key] += out; snap("disp", f"폐액 {out:.0f} µL", name, wn)
                else:
                    s = W(name, wn)
                    if in_liquid:
                        tip["contact"].add(key)
                    if s["attached"] and flow > THR["shear_flow"] and s["tryple_at"] is None:   # TrypLE 반응 뒤 묽히는 배지는 떼어 내는 단계라 제외
                        issue("warn", "shear", f"{name} {wn}: 붙어 있는 세포 위로 {flow:.0f} µL/s로 분주 (가정 기준 {THR['shear_flow']} µL/s)", key)
                    for k in moved:
                        s["comp"][k] += moved[k]
                    s["vol"] += out; s["susp"] += mvc
                    if mvc > 0 and tip.get("origin") and name in ("new_plate", "tubes") and wells[tip["origin"]].get("left_at") is None:
                        wells[tip["origin"]]["left_at"] = t           # 이 well의 세포가 희석액을 떠난(또는 튜브로 옮겨진) 시각
                    if moved["tryple"] > 100 and s["attached"] and s["tryple_at"] is None:
                        s["tryple_at"] = t
                    if s["tryple_at"] is not None and s["neutral_at"] is None and moved["media"] > 500:
                        s["neutral_at"] = t; s["tryple_s"] = t - s["tryple_at"]; s["attached"] = False; s["susp"] += s["cells"]; s["cells"] = 0.0
                        over = s["tryple_s"] - P["tryple_min"] * 60
                        if CL:                                   # cluster 계대: 목표가 아니라 허용 창(2~5분)으로 본다
                            lo, hi = P["dissoc_window"]
                            if not lo * 60 <= s["tryple_s"] <= hi * 60:
                                issue("warn", "tryple", f"{name} {wn}: {DN}에 {s['tryple_s'] / 60:.1f}분 (프로토콜 창 {lo}~{hi}분 밖. 길면 덩어리가 작아짐)", key)
                            over = 0
                        if over > THR["tryple_over_bad"]:
                            issue("bad", "tryple", f"{name} {wn}: {DN}에 {s['tryple_s'] / 60:.1f}분 노출 (목표 {P['tryple_min']}분보다 {over / 60:.1f}분 초과)", key)
                        elif over > THR["tryple_over_warn"]:
                            issue("warn", "tryple", f"{name} {wn}: {DN}에 {s['tryple_s'] / 60:.1f}분 노출 (목표 {P['tryple_min']}분보다 {over / 60:.1f}분 초과)", key)
                    dry_tick(s, key)
                    snap("disp", f"{name} {wn}에 {out:.0f} µL 분주", name, wn)
            continue
        snap("note", text)

    for key, s in wells.items():               # 끝까지 말라 있던 well
        if s["dry_since"] is not None:
            dur = t - s["dry_since"]; s["dry_max"] = max(s["dry_max"], dur)
            issue("bad", "dry", f"{key[0]} {key[1]}: 끝날 때까지 액체 없이 {dur:.0f}초 (다시 채워지지 않음)", key)
    out_s = t - incub_s                        # 인큐베이터에 넣어 둔 시간은 뺀다
    if out_s > THR["out_bad"]:
        issue("bad", "out", f"세포가 인큐베이터 밖에 {out_s / 60:.0f}분 있음 (가정 기준 {THR['out_bad'] // 60}분 초과). 덱 위는 실온·CO₂ 없음")
    elif out_s > THR["out_warn"]:
        issue("warn", "out", f"세포가 인큐베이터 밖에 {out_s / 60:.0f}분 있음 (가정 기준 {THR['out_warn'] // 60}분 초과)")
    temp_end = ENVP["deck"] + (ENVP["temp"] - ENVP["deck"]) * math.exp(-out_s / 60 / ENVP["tau_min"])
    issue("info", "env", f"사람 iPSC 기준은 {ENVP['temp']:.0f} °C · CO₂ {ENVP['co2']:.0f}%. 덱({ENVP['deck']:.0f} °C, CO₂ 공급 없음)에 {out_s / 60:.0f}분 있으면 배지 온도는 약 {temp_end:.0f} °C까지 내려가고 pH는 올라감 (식는 속도는 가정: 시간 상수 {ENVP['tau_min']}분)")
    ex = [s["tryple_s"] for s in wells.values() if s["tryple_s"]]
    if ex:
        if max(ex) - min(ex) > THR["tryple_spread_warn"]:
            issue("warn", "spread", f"well마다 {DN} 노출 시간이 다름: {min(ex) / 60:.1f}분 ~ {max(ex) / 60:.1f}분")
        if not incub_s and not CL:
            issue("info", "rt", "TrypLE 반응을 덱 위(실온)에서 기다림. 37°C가 필요하면 인큐베이터나 가열 모듈로 옮기는 단계가 있어야 함")
    contact = None
    cw = [s for s in wells.values() if s["tryple_s"] is not None]
    if CL and cw:
        rp = [((s.get("left_at") or t) - s["neutral_at"]) for s in cw]
        issue("warn" if max(rp) > THR["replate_warn"] else "info", "replate", f"배지를 넣은 뒤 새 plate로 옮길 때까지 최대 {max(rp):.0f}초 (가정 기준 {THR['replate_warn']}초. 프로토콜은 '다시 붙기 전에 빨리'라고만 함)")
        issue("info", "contact", f"EDTA 접촉 {min(ex) / 60:.1f}~{max(ex) / 60:.1f}분(첫 헹굼부터 셈). EDTA는 배지를 넣기 전에 빼므로 중화·원심분리가 없음. 효소가 아니라 세포가 덩어리로 떨어지고, 세포 수는 세지 않고 비율(1:{round(P['neutral_ul'] / P['seed_ul'])})로 나눔")
        cw = []
    if cw:
        conc = P["tryple_ul"] / (P["tryple_ul"] + P["neutral_ul"])
        full = [s["tryple_s"] for s in cw]
        dil = [((spin_end[0] if spin_end[0] is not None else (s.get("left_at") or t)) - s["neutral_at"]) for s in cw]
        dilc = [((s.get("left_at") or t) - s["neutral_at"]) for s in cw]      # 묽힌 뒤 well을 떠날 때까지(파종 또는 튜브로 수거)
        tot = [a + b for a, b in zip(full, dil)]; idx = [a + conc * b for a, b in zip(full, dil)]
        mm = lambda xs: [round(min(xs) / 60, 1), round(max(xs) / 60, 1)]
        contact = dict(full=mm(full), dil=mm(dil), collect=mm(dilc), total=mm(tot), index=mm(idx), conc=round(conc * 100))
        if spin_end[0] is not None:
            if max(dil) > THR["dil_bad"]:
                issue("bad", "dil", f"묽힌 뒤 TrypLE을 버릴 때까지 최대 {max(dil) / 60:.1f}분 — 실무 기준 {THR['dil_bad'] // 60}분 초과 (원심분리 5분 + 옮기고 버리는 1분 가정, 3분이면 {max(dil) / 60 - 2:.1f}분)")
        else:
            issue("info", "dil", f"TrypLE을 버리지 않는 방식(희석 계대). 묽힌 뒤 {THR['dil_bad'] // 60}분 안에 원심분리로 버리는 실무 기준과는 다른 공정. 자동화 문헌에 원심분리 없는 single cell 계대 사례가 있으나(Accutase, 세포주 1개, 3 계대) TrypLE로 확인된 것은 아님. 묽힌 뒤 well을 떠날 때까지 최대 {max(dilc) / 60:.1f}분")
        after = "원심분리로 제거" if spin_end[0] is not None else f"파종 뒤에도 새 well에 약 {round(100 * P['seed_ul'] * conc / (P['seed_media_ul'] + P['seed_ul']), 1)}% 남음(다음 배지 교체까지)"
        issue("info", "contact", f"TrypLE가 든 용액에 세포가 있던 시간: 원액 {contact['full'][0]}~{contact['full'][1]}분 + {contact['conc']}% 희석액 {contact['dil'][0]}~{contact['dil'][1]}분 = 합계 {contact['total'][0]}~{contact['total'][1]}분. 농도×시간으로 원액에 환산하면 {contact['index'][0]}~{contact['index'][1]}분(참고 지표, 세포 반응을 검증한 값 아님). {after}")
    seeds = []
    for key, s in wells.items():
        if key[0] == "new_plate" and s["susp"] > 0:
            dens = s["susp"] / AREA6; carry = s["comp"]["tryple"] / s["vol"]
            seeds.append(dict(w=key[1], cells=round(s["susp"]), dens=round(dens), tryple_pct=round(carry * 100, 1)))
    if seeds:
        ds = [x["dens"] for x in seeds]
        issue("info", "seed", f"예상 파종 밀도 {min(ds):,} ~ {max(ds):,} cells/cm² (가정: 세포가 전부 떨어지고 고르게 섞임). {DN} 잔량 {max(x['tryple_pct'] for x in seeds)}% ({'원심분리로 제거' if P['mode'] == 'passage_spin' else '넣기 전에 제거' if CL else '원심분리 없이 희석'})")
    for i in issues:
        i["t"] = min(i["t"], math.floor(t))
    summary = dict(dur=math.ceil(t), tips=tips_used, n_events=len(events), media_left=round(stock[("media", "A1")]), waste=round(stock[("waste", "A1")]),
                   dry_max=round(max([s["dry_max"] for s in wells.values()] or [0])), tryple=[round(x) for x in ex], dissoc=DN, seeds=seeds, contact=contact,
                   tr_times=[[k[1], round(s["tryple_at"], 1), round(s["neutral_at"], 1)] for k, s in wells.items() if s["tryple_at"] is not None and s["neutral_at"] is not None],
                   bad=sum(i["level"] == "bad" for i in issues), warn=sum(i["level"] == "warn" for i in issues))
    return dict(id=sc["id"], title=sc["title"], params={k: v for k, v in P.items() if k not in ("id", "title")}, labware=list(lab.values()), events=events, issues=issues, summary=summary, failed=False, code=src)


if __name__ == "__main__":
    out = []
    for sc in SCENARIOS:
        run_scenario._parked, run_scenario._returning = {}, False
        if sc.get("mode") == "passage_cluster":  # EDTA를 넣는 주기(D)와 수확 주기(H)를 같게 맞추고, 접촉 시간이 목표가 되도록 대기 시간을 정한다
            tt = run_scenario(sc)["summary"]["tr_times"]; D, H = tt[1][1] - tt[0][1], tt[1][2] - tt[0][2]
            sc = {**sc, "dis_pad_s": round(max(0.0, H - D), 1), "har_pad_s": round(max(0.0, D - H), 1)}
            run_scenario._parked, run_scenario._returning = {}, False
            e = min(n - a for _, a, n in run_scenario(sc)["summary"]["tr_times"])
            sc = {**sc, "edta_wait_s": round(max(0.0, {**BASE, **sc}["tryple_min"] * 60 - e), 1)}
            run_scenario._parked, run_scenario._returning = {}, False
        if sc.get("harvest") == "seq":          # 1차: 대기 없이 돌려 TrypLE 주기(D)와 수확 주기(H)를 얻고, D를 H에 맞춘다
            tt = run_scenario(sc)["summary"]["tr_times"]
            if len(tt) > 1:
                sc = {**sc, "dis_pad_s": round(max(0.0, (tt[1][2] - tt[0][2]) - (tt[1][1] - tt[0][1])), 1)}
            run_scenario._parked, run_scenario._returning = {}, False
        if sc.get("order") == "paced" or sc.get("pace"):
            # 1차 실행으로 well별 TrypLE 투입·중화 시각을 얻고, 노출이 목표와 같아지도록 대기 시간을 계산해 다시 돌린다.
            # 실제 기기에서는 물로 한 번 돌려 잰 시각으로 같은 계산을 한다.
            r0 = run_scenario(sc); T = {**BASE, **sc}["tryple_min"] * 60
            need = [a + T - n for _, a, n in r0["summary"]["tr_times"]]          # well i가 중화되기 전까지 더 기다려야 하는 시간
            if sc.get("pace") and min(need) < 0:                                 # 인큐베이터 시간을 줄여야 맞는 경우
                cut = -min(need); sc = {**sc, "tryple_incub_min": round(max(0.5, sc["tryple_incub_min"] - cut / 60), 2)}; need = [x + cut for x in need]
            gaps, acc = [], 0.0
            for g in need:
                gaps.append(round(max(0.0, g - acc), 1)); acc += gaps[-1]
            sc = {**sc, "pace_gap_s": gaps}
            run_scenario._parked, run_scenario._returning = {}, False
        try:
            r = run_scenario(sc)
        except Exception:
            traceback.print_exc(); sys.exit(1)
        out.append(r)
        s = r["summary"]
        print(f"{sc['id']:10s} {s.get('dur', 0) / 60:5.1f}분 팁{s.get('tips', 0):3d} 이벤트{s.get('n_events', 0):4d} 최대건조{s.get('dry_max', 0):4d}s bad{s.get('bad', '-')} warn{s.get('warn', '-')}")
        for i in r["issues"]:
            print("    ", i["level"], f"{i['t'] / 60:5.1f}분", i["text"])
    (HERE / "out/scenarios.json").write_text(json.dumps(dict(thr=THR, scenarios=out), ensure_ascii=False), encoding="utf-8")
    print("bytes", (HERE / "out/scenarios.json").stat().st_size)
