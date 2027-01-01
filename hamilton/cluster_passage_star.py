"""iPSC 6-well cluster 계대 (EDTA, 원심분리 없음) — Hamilton STAR용 (PyLabRobot), 채널 8개.

Flex 판(protocols/ipsc_common.py 의 passage_cluster)과 같은 순서다. 다른 점 두 가지:
1) 한 열(A행·B행)을 두 채널이 동시에 처리한다 → plate 한 장에 3번.
2) 팁을 바꿔 들지 않는다. 채널 0·1, 2·3, 4·5가 열마다의 폐액 팁을, 6·7이 EDTA 전용 팁을 처음부터 끝까지 들고 있다.
   1채널 로봇에서는 well마다 팁을 네 번 바꿔 들어야 했다.
6 well을 한 번에 잡지는 못한다: STAR의 채널은 앞뒤(Y) 한 줄로만 벌어지고, 6-well은 가로로 놓으면 그 방향에 well이 2개뿐이다.
확인하지 못한 것: 다른 채널이 팁을 든 채로 6·7번 채널이 뒤쪽 well에 닿는지(채널 간 최소 간격 9 mm)는 기록 전용 백엔드가 검사하지 않는다. 실제 기기에서 확인해야 한다.
순서: 새 plate에 배지 → 열마다 [배지 제거 → EDTA 헹굼(바로 제거) → EDTA] → 덱 위 실온 대기 → 열마다 [EDTA 제거 → 배지로 씻어 내려 → 새 plate로 1:6].
실제 기기에서는 backend=STARBackend() 로 바꾸고, 쓴 팁은 폐기 위치로 버린다(여기서는 기록을 단순하게 하려고 제자리에 둔다).
"""
from pylabrobot.liquid_handling import LiquidHandler
from pylabrobot.resources import (STARLetDeck, TIP_CAR_480_A00, PLT_CAR_L5AC_A00, hamilton_96_tiprack_1000uL_filter,
                                  CellTreat_6_wellplate_16300ul_Fb, AGenBio_1_troughplate_190000uL_Fl)

ASP_CELLS, DISP_CELLS, ASP_STOCK, FAST = 180.0, 215.0, 500.0, 500.0   # µL/s. 세포 위 흡인·분주는 Flex 판과 같은 값, FAST는 보통 손 pipetting 속도 가정
WASTE_CH, EDTA_CH = [[0, 1], [2, 3], [4, 5]], [6, 7]


def build_deck():
    deck = STARLetDeck()
    tip_car = TIP_CAR_480_A00(name="tip_carrier"); tip_car[0] = tips = hamilton_96_tiprack_1000uL_filter(name="tips")
    deck.assign_child_resource(tip_car, rails=1)
    car = PLT_CAR_L5AC_A00(name="plate_carrier")
    car[0] = plate = CellTreat_6_wellplate_16300ul_Fb(name="plate1")
    car[1] = new = CellTreat_6_wellplate_16300ul_Fb(name="new_plate")
    deck.assign_child_resource(car, rails=8)
    car2 = PLT_CAR_L5AC_A00(name="reagent_carrier")
    car2[0] = media = AGenBio_1_troughplate_190000uL_Fl(name="media")
    car2[1] = waste = AGenBio_1_troughplate_190000uL_Fl(name="waste")
    car2[2] = edta = AGenBio_1_troughplate_190000uL_Fl(name="edta")
    deck.assign_child_resource(car2, rails=15)
    return deck, plate, new, media, waste, edta, tips


async def run(backend, n_plates=1, order="column", media_ul=2000.0, edta_ul=1000.0, seed_ul=333.0, mix_n=2, pad_e=0.0, pad_h=0.0, wait_s=0.0, **_):
    deck, plate, new, media, waste, edta, tips = build_deck()
    lh = LiquidHandler(backend=backend, deck=deck)
    await lh.setup()
    m, w, e = media.get_item("A1"), waste.get_item("A1"), edta.get_item("A1")
    pair = lambda col: [tips.get_item(f"A{col}"), tips.get_item(f"B{col}")]
    cols = [[f"A{c}", f"B{c}"] for c in (1, 2, 3)]

    async def move(ch, src, dst, vol, asp, disp, h_src, h_dst):     # 두 채널이 같은 양을 동시에
        left = vol
        while left > 0:
            v = min(1000.0, left)
            await lh.aspirate(src, vols=[v, v], use_channels=ch, flow_rates=[asp] * 2, liquid_height=[h_src] * 2)
            await lh.dispense(dst, vols=[v, v], use_channels=ch, flow_rates=[disp] * 2, liquid_height=[h_dst] * 2)
            left -= v

    backend.note("새 plate에 배지 분주")
    await lh.pick_up_tips(pair(1), use_channels=[0, 1])           # 팁 열 1: 새 plate용 배지
    for names in cols:
        await move([0, 1], [m, m], [new.get_item(n) for n in names], media_ul - seed_ul, ASP_STOCK, DISP_CELLS, 2.0, 14.0)
    await lh.drop_tips(pair(1), use_channels=[0, 1])
    backend.note("팁 8개를 한 번에 들기 (폐액 3쌍 + EDTA 1쌍)")
    for i, ch in enumerate(WASTE_CH):                             # 팁 열 3~5: 열마다의 폐액 팁
        await lh.pick_up_tips(pair(3 + i), use_channels=ch)
    await lh.pick_up_tips(pair(2), use_channels=EDTA_CH)          # 팁 열 2: EDTA 전용(액체에 닿지 않음)
    for i, names in enumerate(cols):
        wells = [plate.get_item(n) for n in names]
        backend.note(f"배지 제거 후 EDTA 헹굼 · {names[0]}·{names[1]}")
        await move(WASTE_CH[i], wells, [w, w], media_ul, ASP_CELLS, 250.0, 1.0, 30.0)
        await move(EDTA_CH, [e, e], wells, edta_ul, ASP_STOCK, DISP_CELLS, 2.0, 14.0)
        await move(WASTE_CH[i], wells, [w, w], edta_ul, ASP_CELLS, 250.0, 1.0, 30.0)
        backend.note(f"EDTA 넣고 두기 · {names[0]}·{names[1]}")
        await move(EDTA_CH, [e, e], wells, edta_ul, ASP_STOCK, DISP_CELLS, 2.0, 14.0)
        if pad_e and i < len(cols) - 1:
            backend.wait(pad_e, "간격 맞추기")
    backend.note("기다리는 동안: EDTA 팁을 내려놓고 첫 열을 옮길 새 팁을 든다")
    await lh.drop_tips(pair(2), use_channels=EDTA_CH)
    wash_ch = [EDTA_CH, WASTE_CH[0], WASTE_CH[1]]                 # 열 1은 6·7번, 열 2는 (그때 비는) 0·1번, 열 3은 2·3번 채널로 옮긴다
    await lh.pick_up_tips(pair(6), use_channels=wash_ch[0])       # 팁 열 6~8: 씻어 내려 옮기는 팁(열마다 새것)
    if wait_s:
        backend.wait(wait_s, "EDTA 반응 (덱 위, 실온)")
    for i, names in enumerate(cols):
        wells = [plate.get_item(n) for n in names]
        if pad_h and i > 0:
            backend.wait(pad_h, "간격 맞추기")
        backend.note(f"EDTA 제거 → 배지로 씻어 내려 새 plate로 · {names[0]}·{names[1]}")
        await move(WASTE_CH[i], wells, [w, w], edta_ul, ASP_CELLS, 250.0, 1.0, 30.0)
        await move(wash_ch[i], [m, m], wells, media_ul, FAST, FAST, 2.0, 14.0)
        for _ in range(mix_n):                                    # 덩어리를 깨지 않게 횟수를 적게
            await move(wash_ch[i], wells, wells, 800.0, FAST, FAST, 1.0, 3.0)
        await move(wash_ch[i], wells, [new.get_item(n) for n in names], seed_ul, FAST, DISP_CELLS, 1.5, 14.0)
        if i < len(cols) - 1:                                     # 다음 열을 옮길 새 팁: 방금 끝난 열의 폐액 채널에 든다
            await lh.drop_tips(pair(3 + i), use_channels=WASTE_CH[i])
            await lh.pick_up_tips(pair(7 + i), use_channels=WASTE_CH[i])
    await lh.return_tips()
    backend.note("끝: 새 plate를 인큐베이터로")
    await lh.stop()
