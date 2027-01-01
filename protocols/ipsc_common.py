"""iPSC 6-well 배양 자동화 — Opentrons Flex 프로토콜 공통부.

이 파일의 run()은 실제 Flex에서 돌릴 수 있는 Python Protocol API 코드입니다.
PARAMS만 바꿔 media change와 계대 시나리오를 만듭니다 (build.py가 PARAMS를 채워 파일을 생성).
주석 '@...' 은 시뮬레이터가 단계 이름으로 읽는 표시입니다.
"""
from opentrons import protocol_api

requirements = {"robotType": "Flex", "apiLevel": "2.20"}
PARAMS = {}  # build.py가 채움

SRC_SLOTS = ["D1", "D2", "C1", "C2"]          # 유지 중인 plate
WELLS = ["A1", "A2", "A3", "B1", "B2", "B3"]


def run(p: protocol_api.ProtocolContext):
    P = PARAMS
    plates = [p.load_labware("corning_6_wellplate_16.8ml_flat", SRC_SLOTS[i], label=f"plate{i + 1}") for i in range(P["n_plates"])]
    new_plate = p.load_labware("corning_6_wellplate_16.8ml_flat", "B1", label="new_plate") if P["mode"] in ("passage", "passage_spin", "passage_cluster") else None
    media = p.load_labware("nest_1_reservoir_290ml", "B2", label="media")["A1"]
    waste = p.load_labware("nest_1_reservoir_290ml", "B3", label="waste")["A1"]
    sample_rack = p.load_labware("opentrons_24_tuberack_nest_1.5ml_snapcap", "A1", label="samples") if P.get("sample_ul") else None   # 분석 시료(qPCR용) 튜브
    small = p.load_labware("nest_12_reservoir_15ml", "A2", label="reagents")
    dpbs, tryple = small["A1"], small["A12"]
    racks = [p.load_labware("opentrons_flex_96_tiprack_1000ul", s) for s in ("D3", "C3")]
    p.load_trash_bin("A3")
    pip = p.load_instrument("flex_1channel_1000", "left", tip_racks=racks)

    SLOW = P.get("asp_rate_cells", 0.25)       # 세포 위에서 빨아들일 때 속도 배율 (716 µL/s 기준)
    GENTLE = P.get("disp_rate_cells", 0.3)     # 세포 위로 넣을 때 속도 배율

    # 팁 두 개를 번갈아 쓰기: clean(시약 전용, well 안에 안 들어감) / dirty(폐액 전용)
    park = {"clean": racks[1]["A1"], "dirty": racks[1]["A2"]}
    held = {"now": None}

    def use(kind):                             # 지금 든 팁을 제자리에 돌려놓고 다른 팁을 듦
        if held["now"] == kind:
            return
        if held["now"]:
            pip.return_tip()
        pip.pick_up_tip(park[kind])
        held["now"] = kind

    def done():
        if held["now"]:
            pip.return_tip()
            held["now"] = None

    def remove(well, vol):                     # well의 액체를 폐액통으로
        left = vol
        while left > 0:
            v = min(1000, left)
            pip.aspirate(v, well.bottom(1.0), rate=SLOW)
            pip.dispense(v, waste.top(-2))
            left -= v

    def add(src, well, vol):                   # 시약을 well 벽 쪽 위에서 천천히 (팁이 액체에 닿지 않음)
        left = vol
        while left > 0:
            v = min(1000, left)
            pip.aspirate(v, src.bottom(2.0))
            pip.dispense(v, well.top(-3), rate=GENTLE)
            left -= v

    # ---------------- media change ----------------
    if P["mode"] == "media_change":
        vol = P["media_ul"]
        if P["order"] == "batch":              # 전부 빼고 나서 전부 넣기
            for i, pl in enumerate(plates):
                p.comment(f"@phase|배지 제거|plate{i + 1}")
                pip.pick_up_tip()
                for w in WELLS:
                    remove(pl[w], vol)
                pip.drop_tip()
            p.comment("@phase|새 배지 분주|all")
            pip.pick_up_tip()
            for pl in plates:
                for w in WELLS:
                    add(media, pl[w], vol)
            pip.drop_tip()
        elif P["order"] == "well":             # well 하나씩: 빼고 바로 넣기 (팁 두 개 번갈아)
            for i, pl in enumerate(plates):
                p.comment(f"@phase|well마다 제거 후 바로 분주|plate{i + 1}")
                done()
                park["dirty"] = racks[1].wells()[i + 1]   # plate마다 폐액 팁을 새로 (plate 간 교차 오염 방지)
                for w in WELLS:
                    use("dirty")
                    remove(pl[w], vol)
                    use("clean")
                    add(media, pl[w], vol)
            done()
        else:                                  # plate 하나씩: 빼고 바로 넣기
            for i, pl in enumerate(plates):
                p.comment(f"@phase|배지 제거|plate{i + 1}")
                pip.pick_up_tip()
                for w in WELLS:
                    remove(pl[w], vol)
                pip.drop_tip()
                p.comment(f"@phase|새 배지 분주|plate{i + 1}")
                pip.pick_up_tip()
                for w in WELLS:
                    add(media, pl[w], vol)
                pip.drop_tip()

    # ---------------- 계대 (TrypLE, 원심분리 없이 희석) ----------------
    if P["mode"] == "passage":
        src = plates[0]
        wells = P.get("wells") or WELLS[: P["n_wells"]]   # 콜로니 QC를 통과한 well만 (없으면 앞에서부터 n_wells개)
        p.comment("@phase|새 plate에 배지 미리 분주|new_plate")
        pip.pick_up_tip()
        for w in WELLS:
            add(media, new_plate[w], P["seed_media_ul"])
        pip.drop_tip()

        def wash_and_tryple(w):
            if P["tips"] == "shared":          # 팁 하나로 제거와 시약 흡인을 모두 함 (나쁜 예)
                pip.pick_up_tip()
                p.comment(f"@phase|배지 제거|{w}")
                remove(src[w], P["media_ul"])
                for k in range(2):
                    p.comment(f"@phase|DPBS 세척 {k + 1}/2|{w}")
                    pip.aspirate(P["dpbs_ul"], dpbs.bottom(2.0))
                    pip.dispense(P["dpbs_ul"], src[w].top(-3), rate=GENTLE)
                    pip.aspirate(P["dpbs_ul"], src[w].bottom(1.0), rate=SLOW)
                    pip.dispense(P["dpbs_ul"], waste.top(-2))
                pip.drop_tip()
                p.comment(f"@phase|TrypLE 넣기|{w}")
                pip.pick_up_tip()
                pip.aspirate(P["tryple_ul"], tryple.bottom(2.0))
                pip.dispense(P["tryple_ul"], src[w].top(-3), rate=GENTLE)
                pip.drop_tip()
                return
            p.comment(f"@phase|배지 제거|{w}")
            use("dirty")
            remove(src[w], P["media_ul"])
            for k in range(2):
                p.comment(f"@phase|DPBS 세척 {k + 1}/2|{w}")
                use("clean")
                add(dpbs, src[w], P["dpbs_ul"])
                use("dirty")
                remove(src[w], P["dpbs_ul"])
            p.comment(f"@phase|TrypLE 넣기|{w}")
            use("clean")
            add(tryple, src[w], P["tryple_ul"])
            done()

        def wait_tryple(w):
            """TrypLE 반응을 기다린다. 박리 확인이 설정돼 있으면 목표 시각에 맞춰 촬영하고, 판정에 따라 연장한다.
            실제 Flex에서는 측정값을 실행 중에 넣을 수 없어 '촬영 전까지 / 촬영 후' 두 번의 실행으로 나뉜다. 여기서는 판정 결과를 PARAMS로 받아 이어서 돈다."""
            d = P.get("detach", {}).get(w)
            if not d:
                p.delay(minutes=P["tryple_min"], msg="@wait|TrypLE 반응")
                return True
            p.delay(minutes=P["tryple_min"] - P["img_min"], msg="@wait|TrypLE 반응")
            for k in range(d["checks"]):
                p.delay(minutes=P["img_min"], msg=f"@wait|박리 확인 촬영 {k + 1}회차")
                if k < d["checks"] - 1:
                    p.delay(minutes=d["extend_min"], msg="@wait|TrypLE 연장")
            return d["action"] == "proceed"

        def harvest_and_seed(w, dest, ok=True, neutralized=False):
            pip.pick_up_tip()
            if not neutralized:
                p.comment(f"@phase|배지로 중화|{w}")
                add(media, src[w], P["neutral_ul"])
            seed_ul = P.get("seed_ul_by_well", {}).get(w, P["seed_ul"])
            if not ok:                         # 박리 기준 미달로 보류: TrypLE에 두지 않도록 중화까지만 하고 사람에게 넘김
                p.comment(f"@phase|보류: 중화만 하고 멈춤|{w}")
                pip.drop_tip()
                return
            p.comment(f"@phase|풀어 주기 (pipetting)|{w}")
            for _ in range(P["mix_n"]):
                pip.aspirate(800, src[w].bottom(1.0), rate=0.5)
                pip.dispense(800, src[w].bottom(3.0), rate=0.5)
            if P.get("count_min"):
                p.delay(minutes=P["count_min"], msg="@wait|cell counting (세포 수·생존율)")
            if seed_ul <= 0:                   # 생존율 기준 미달로 보류: 파종하지 않음
                p.comment(f"@phase|보류: 파종하지 않음|{w}")
                pip.drop_tip()
                return
            p.comment(f"@phase|새 plate에 파종|{w}")
            pip.aspirate(seed_ul, src[w].bottom(1.5), rate=0.5)
            pip.dispense(seed_ul, new_plate[dest].top(-3), rate=GENTLE)
            if sample_rack:                    # 남은 현탁액에서 분석 시료를 튜브로 (이후 RNA 추출·cDNA 합성은 덱 밖)
                p.comment(f"@phase|분석 시료 채취|{w} → 튜브 {dest}")
                pip.aspirate(P["sample_ul"], src[w].bottom(1.5), rate=0.5)
                pip.dispense(P["sample_ul"], sample_rack[dest].top(-3), rate=GENTLE)
            pip.drop_tip()

        if P["order"] == "batch":              # 모든 well에 TrypLE → 기다림 → 하나씩 수확
            for w in wells:
                wash_and_tryple(w)
            p.delay(minutes=P["tryple_min"], msg="@wait|TrypLE 반응")
            for i, w in enumerate(wells):
                harvest_and_seed(w, WELLS[i])
        elif P["order"] == "paced":            # TrypLE를 넣은 간격 그대로 중화한다 → 모든 well의 노출 시간이 같아진다
            for w in wells:                    # 1) 세척을 먼저 끝낸다. 두 번째 DPBS는 넣어 둔다(well이 마르지 않게)
                p.comment(f"@phase|배지 제거|{w}")
                use("dirty"); remove(src[w], P["media_ul"])
                p.comment(f"@phase|DPBS 세척 1/2|{w}")
                use("clean"); add(dpbs, src[w], P["dpbs_ul"])
                use("dirty"); remove(src[w], P["dpbs_ul"])
                p.comment(f"@phase|DPBS 세척 2/2 (넣어 둠)|{w}")
                use("clean"); add(dpbs, src[w], P["dpbs_ul"])
            for w in wells:                    # 2) DPBS를 빼고 바로 TrypLE. 이 간격이 노출 시간의 기준이 된다
                p.comment(f"@phase|DPBS 제거 후 TrypLE|{w}")
                use("dirty"); remove(src[w], P["dpbs_ul"])
                use("clean"); add(tryple, src[w], P["tryple_ul"])
            done()
            gaps = P.get("pace_gap_s") or [0] * len(wells)   # 중화 전 대기(초). 시뮬레이터가 계산해 넣는다. 실제 기기에서는 물로 돌려 잰 시간으로 다시 맞춘다
            pip.pick_up_tip()                  # 중화용 팁 하나: well 속 액체에 닿지 않는 높이에서 분주
            for i, w in enumerate(wells):
                if gaps[i] > 0:
                    p.delay(seconds=gaps[i], msg="@wait|TrypLE 반응" if i == 0 else "@wait|간격 맞추기")
                p.comment(f"@phase|배지로 중화|{w}")
                add(media, src[w], P["neutral_ul"])
            pip.drop_tip()
            for i, w in enumerate(wells):
                harvest_and_seed(w, WELLS[i], neutralized=True)
        else:                                  # well 하나씩 끝까지
            for i, w in enumerate(wells):
                wash_and_tryple(w)
                ok = wait_tryple(w)
                harvest_and_seed(w, WELLS[i], ok)
    p.comment("@phase|끝|all")

    # ---------------- passage with centrifugation ----------------
    # 수확(로봇) → 원심분리·재부유·cell counting(사람) → 파종(로봇). 실제 Flex에서는 파종 부피를 세포 농도로 계산해야 하므로
    # 수확과 파종이 서로 다른 실행이 된다. 여기서는 예상 농도로 계산한 파종 부피를 PARAMS로 받아 이어서 돈다.
    if P["mode"] == "passage_spin":
        src = plates[0]
        wells = P.get("wells") or WELLS[: P["n_wells"]]
        tube = p.load_labware("opentrons_10_tuberack_falcon_4x50ml_6x15ml_conical", "A1", label="tubes")["A1"]   # 15 mL 수거 튜브
        dpbs_tip, tryple_tip = racks[1].wells()[0], racks[1].wells()[1]      # 시약 전용 팁: well 속 액체에 닿지 않음

        def swap(tipwell):
            if pip.has_tip:
                pip.return_tip()
            pip.pick_up_tip(tipwell)

        for i, w in enumerate(wells):          # 1) well 하나씩: 배지를 빼고 바로 DPBS
            p.comment(f"@phase|배지 제거 후 바로 DPBS|{w}")
            swap(racks[1].wells()[i + 2]); remove(src[w], P["media_ul"])
            swap(dpbs_tip); add(dpbs, src[w], P["dpbs_ul"])
        for i, w in enumerate(wells):          # 2) well 하나씩: DPBS를 빼고 바로 TrypLE
            p.comment(f"@phase|DPBS 제거 후 바로 TrypLE|{w}")
            swap(racks[1].wells()[i + 2]); remove(src[w], P["dpbs_ul"])
            swap(tryple_tip); add(tryple, src[w], P["tryple_ul"])
            if P.get("dis_pad_s") and i < len(wells) - 1:   # 수확 한 well 주기에 맞춰 TrypLE 간격을 벌린다(시뮬레이터가 계산)
                p.delay(seconds=P["dis_pad_s"], msg="@wait|간격 맞추기")
        pip.return_tip()
        p.delay(minutes=P["tryple_incub_min"], msg="@wait|TrypLE 반응 (plate는 인큐베이터에)")
        seq = P.get("harvest") == "seq"
        if seq:                                # 3') well 하나씩: 묽히고 바로 풀어서 튜브로. 먼저 묽힌 well이 기다리는 시간이 가장 짧다
            R = P.get("harvest_rate", 0.7)     # 보통 손 pipetting 속도 가정: 716 µL/s × 0.7 ≈ 500 µL/s
            gaps = P.get("pace_gap_s") or [0] * len(wells)
            for i, w in enumerate(wells):
                if gaps[i] > 0:
                    p.delay(seconds=gaps[i], msg="@wait|간격 맞추기")
                p.comment(f"@phase|묽히고 바로 풀어서 튜브로|{w}")
                pip.pick_up_tip()
                left = P["neutral_ul"]
                while left > 0:
                    v = min(1000, left)
                    pip.aspirate(v, media.bottom(2.0), rate=R)
                    pip.dispense(v, src[w].top(-3), rate=R)
                    left -= v
                for _ in range(P["mix_n"]):
                    pip.aspirate(800, src[w].bottom(1.0), rate=R)
                    pip.dispense(800, src[w].bottom(3.0), rate=R)
                left = P["tryple_ul"] + P["neutral_ul"]
                while left > 0:
                    v = min(1000, left)
                    pip.aspirate(v, src[w].bottom(1.0), rate=R)
                    pip.dispense(v, tube.top(-10), rate=R)
                    left -= v
                pip.drop_tip()
        if not seq:
            p.comment("@phase|모든 well에 먼저 배지를 넣어 묽히기|all")   # 3) 수거가 well마다 오래 걸리므로 중화를 먼저 끝낸다
            gaps = P.get("pace_gap_s") or [0] * len(wells)   # TrypLE를 넣은 간격 그대로 중화하기 위한 대기(초). 시뮬레이터가 계산
            pip.pick_up_tip()
            for i, w in enumerate(wells):
                if gaps[i] > 0:
                    p.delay(seconds=gaps[i], msg="@wait|간격 맞추기")
                add(media, src[w], P["neutral_ul"])
            pip.drop_tip()
            for w in wells:                        # 4) well 하나씩 풀어서 튜브로
                p.comment(f"@phase|풀어서 튜브로 수거|{w}")
                pip.pick_up_tip()
                for _ in range(P["mix_n"]):
                    pip.aspirate(800, src[w].bottom(1.0), rate=0.5)
                    pip.dispense(800, src[w].bottom(3.0), rate=0.5)
                left = P["tryple_ul"] + P["neutral_ul"]
                while left > 0:
                    v = min(1000, left)
                    pip.aspirate(v, src[w].bottom(1.0), rate=0.5)
                    pip.dispense(v, tube.top(-10), rate=GENTLE)
                    left -= v
                pip.drop_tip()
        p.comment(f"@spin|A1|{P['resus_ul']}|{P['spin_recovery']}")
        p.delay(minutes=P["spin_min"], msg="@wait|원심분리 → 상층액 제거 → 재부유 → cell counting (사람)")
        p.comment("@phase|새 plate에 배지 분주|new_plate")           # 5) 파종
        pip.pick_up_tip()
        for w in wells:
            add(media, new_plate[w], P["seed_media_ul"] - P["seed_ul"])
        pip.drop_tip()
        p.comment("@phase|세포 현탁액 파종|new_plate")
        pip.pick_up_tip()
        for _ in range(3):
            pip.aspirate(800, tube.bottom(5.0), rate=0.5)
            pip.dispense(800, tube.bottom(15.0), rate=0.5)
        for w in wells:
            pip.aspirate(P["seed_ul"], tube.bottom(5.0), rate=0.5)
            pip.dispense(P["seed_ul"], new_plate[w].top(-3), rate=GENTLE)
        pip.drop_tip()
        p.comment("@phase|끝: 새 plate를 인큐베이터로|all")

    # ---------------- cluster passage (EDTA, 원심분리 없음) ----------------
    # Beers et al. 2012 (Nat Protoc) 순서: 배지 제거 → EDTA 헹굼(바로 제거) → EDTA 2~5분(실온) → EDTA 제거 → 배지로 씻어 내려 바로 새 plate로.
    # 효소가 아니라서 중화·원심분리·계수가 없고, 비율로 나눈다. 덩어리가 다시 붙기 전에 옮겨야 한다.
    if P["mode"] == "passage_cluster":
        src = plates[0]
        wells = P.get("wells") or WELLS[: P["n_wells"]]
        g = P.get("group") or len(wells)
        R = P.get("harvest_rate", 0.7)         # 보통 손 pipetting 속도 가정: 716 µL/s × 0.7 ≈ 500 µL/s
        edta = tryple                          # 같은 시약 자리(A12)에 EDTA 0.5 mM
        edta_tip = racks[1].wells()[0]         # EDTA 전용 팁: well 속 액체에 닿지 않음

        def swap(tipwell):
            if pip.has_tip:
                pip.return_tip()
            pip.pick_up_tip(tipwell)

        p.comment("@phase|새 plate에 배지 분주|new_plate")
        pip.pick_up_tip()
        for w in wells:
            add(media, new_plate[w], P["seed_media_ul"] - P["seed_ul"])
        pip.drop_tip()
        for k in range(0, len(wells), g):
            grp = wells[k:k + g]
            for i, w in enumerate(grp):
                wt = racks[1].wells()[wells.index(w) + 1]      # 폐액 팁은 well마다 하나
                p.comment(f"@phase|배지 제거 후 EDTA 헹굼|{w}")
                swap(wt); remove(src[w], P["media_ul"])
                swap(edta_tip); add(edta, src[w], P["tryple_ul"])
                swap(wt); remove(src[w], P["tryple_ul"])
                p.comment(f"@phase|EDTA 넣고 두기|{w}")
                swap(edta_tip); add(edta, src[w], P["tryple_ul"])
                if P.get("dis_pad_s") and i < len(grp) - 1:
                    p.delay(seconds=P["dis_pad_s"], msg="@wait|간격 맞추기")
            pip.return_tip()
            if P.get("edta_wait_s"):
                p.delay(seconds=P["edta_wait_s"], msg="@wait|EDTA 반응 (덱 위, 실온)")
            for i, w in enumerate(grp):
                if i > 0 and P.get("har_pad_s"):
                    p.delay(seconds=P["har_pad_s"], msg="@wait|간격 맞추기")
                p.comment(f"@phase|EDTA 제거 → 배지로 씻어 내려 새 plate로|{w}")
                pip.pick_up_tip(racks[1].wells()[wells.index(w) + 1]); remove(src[w], P["tryple_ul"]); pip.drop_tip()
                pip.pick_up_tip()
                left = P["neutral_ul"]
                while left > 0:
                    v = min(1000, left)
                    pip.aspirate(v, media.bottom(2.0), rate=R)
                    pip.dispense(v, src[w].top(-3), rate=R)
                    left -= v
                for _ in range(P["mix_n"]):    # 덩어리를 깨지 않게 횟수를 적게
                    pip.aspirate(800, src[w].bottom(1.0), rate=R)
                    pip.dispense(800, src[w].bottom(3.0), rate=R)
                pip.aspirate(P["seed_ul"], src[w].bottom(1.5), rate=R)
                pip.dispense(P["seed_ul"], new_plate[w].top(-3), rate=GENTLE)
                pip.drop_tip()
        pip.pick_up_tip(edta_tip)
        pip.drop_tip()
        p.comment("@phase|끝: 새 plate를 인큐베이터로|all")
