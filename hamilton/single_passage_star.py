"""iPSC 6-well single cell 계대 (TrypLE, 원심분리 없이 희석 파종) — Hamilton STAR용 (PyLabRobot), 채널 8개.

Flex 판(protocols/ipsc_common.py 의 passage, order="paced")과 같은 공정이다: DPBS 세척 2회 → TrypLE → 배지로 묽힘 → 풀어서 일부를 새 plate로.
TrypLE은 버리지 않고 묽혀서 가져간다(새 well에 약 3%). 묽힌 뒤 10분 안에 원심분리로 버리는 공정과는 다른 공정이다.
다른 점:
1) 한 열(A행·B행)을 두 채널이 동시에 처리한다 → plate 한 장에 3번.
2) 폐액 팁 3쌍(채널 0·1, 2·3, 4·5)과 시약 팁 1쌍(6·7)을 계속 들고 있어 팁을 바꿔 들지 않는다.
3) 묽힌 열은 바로 풀어서 옮긴다. 1채널 판은 모든 well을 먼저 묽힌 뒤 차례로 옮겨서, 묽힌 채로 4~6분을 기다렸다.
확인하지 못한 것: 다른 채널이 팁을 든 채로 6·7번 채널이 뒤쪽 well에 닿는지(채널 간 최소 간격 9 mm)는 기록 전용 백엔드가 검사하지 않는다.
TrypLE 반응은 덱 위(실온)에서 기다린다. 37 °C가 필요하면 가열 모듈이나 인큐베이터로 옮기는 단계가 있어야 한다.
"""
from pylabrobot.liquid_handling import LiquidHandler
from pylabrobot.resources import (STARLetDeck, TIP_CAR_480_A00, PLT_CAR_L5AC_A00, hamilton_96_tiprack_1000uL_filter,
                                  CellTreat_6_wellplate_16300ul_Fb, AGenBio_1_troughplate_190000uL_Fl)

ASP_CELLS, DISP_CELLS, ASP_STOCK, FAST = 180.0, 215.0, 500.0, 500.0   # µL/s. 세포 위 흡인·분주는 Flex 판과 같은 값, FAST는 보통 손 pipetting 속도 가정
WASTE_CH, REAGENT_CH = [[0, 1], [2, 3], [4, 5]], [6, 7]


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
    car2[2] = tryple = AGenBio_1_troughplate_190000uL_Fl(name="tryple")
    car2[3] = dpbs = AGenBio_1_troughplate_190000uL_Fl(name="dpbs")
    deck.assign_child_resource(car2, rails=15)
    return deck, plate, new, media, waste, tryple, dpbs, tips


async def run(backend, n_plates=1, order="column", media_ul=2000.0, dpbs_ul=1000.0, tryple_ul=500.0, neutral_ul=1500.0, seed_ul=275.0, seed_media_ul=2000.0,
              mix_n=5, pad_e=0.0, pad_h=0.0, wait_s=0.0, **_):
    deck, plate, new, media, waste, tryple, dpbs, tips = build_deck()
    lh = LiquidHandler(backend=backend, deck=deck)
    await lh.setup()
    m, w, tr, d = media.get_item("A1"), waste.get_item("A1"), tryple.get_item("A1"), dpbs.get_item("A1")
    pair = lambda col: [tips.get_item(f"A{col}"), tips.get_item(f"B{col}")]
    cols = [[f"A{c}", f"B{c}"] for c in (1, 2, 3)]

    async def move(ch, src, dst, vol, asp, disp, h_src, h_dst):     # 두 채널이 같은 양을 동시에
        left = vol
        while left > 0:
            v = min(1000.0, left)
            await lh.aspirate(src, vols=[v, v], use_channels=ch, flow_rates=[asp] * 2, liquid_height=[h_src] * 2)
            await lh.dispense(dst, vols=[v, v], use_channels=ch, flow_rates=[disp] * 2, liquid_height=[h_dst] * 2)
            left -= v

    backend.note("새 plate에 배지 미리 분주")
    await lh.pick_up_tips(pair(1), use_channels=[0, 1])           # 팁 열 1: 새 plate용 배지
    for names in cols:
        await move([0, 1], [m, m], [new.get_item(n) for n in names], seed_media_ul - seed_ul, ASP_STOCK, DISP_CELLS, 2.0, 14.0)
    await lh.drop_tips(pair(1), use_channels=[0, 1])
    backend.note("팁 8개를 한 번에 들기 (폐액 3쌍 + DPBS 1쌍)")
    for i, ch in enumerate(WASTE_CH):                             # 팁 열 3~5: 열마다의 폐액 팁
        await lh.pick_up_tips(pair(3 + i), use_channels=ch)
    await lh.pick_up_tips(pair(2), use_channels=REAGENT_CH)       # 팁 열 2: DPBS 전용(액체에 닿지 않음)
    for i, names in enumerate(cols):
        wells = [plate.get_item(n) for n in names]
        backend.note(f"배지 제거 · DPBS 세척 2회(두 번째는 넣어 둠) · {names[0]}·{names[1]}")
        await move(WASTE_CH[i], wells, [w, w], media_ul, ASP_CELLS, 250.0, 1.0, 30.0)
        await move(REAGENT_CH, [d, d], wells, dpbs_ul, ASP_STOCK, DISP_CELLS, 2.0, 14.0)
        await move(WASTE_CH[i], wells, [w, w], dpbs_ul, ASP_CELLS, 250.0, 1.0, 30.0)
        await move(REAGENT_CH, [d, d], wells, dpbs_ul, ASP_STOCK, DISP_CELLS, 2.0, 14.0)
    await lh.drop_tips(pair(2), use_channels=REAGENT_CH)
    await lh.pick_up_tips(pair(9), use_channels=REAGENT_CH)       # 팁 열 9: TrypLE 전용(액체에 닿지 않음)
    for i, names in enumerate(cols):
        wells = [plate.get_item(n) for n in names]
        backend.note(f"DPBS 제거 후 TrypLE · {names[0]}·{names[1]}")
        await move(WASTE_CH[i], wells, [w, w], dpbs_ul, ASP_CELLS, 250.0, 1.0, 30.0)
        await move(REAGENT_CH, [tr, tr], wells, tryple_ul, ASP_STOCK, DISP_CELLS, 2.0, 14.0)
        if pad_e and i < len(cols) - 1:
            backend.wait(pad_e, "간격 맞추기")
    backend.note("기다리는 동안: 쓴 팁을 모두 내려놓고 옮길 새 팁 3쌍을 든다")
    await lh.drop_tips(pair(9), use_channels=REAGENT_CH)
    for i, ch in enumerate(WASTE_CH):
        await lh.drop_tips(pair(3 + i), use_channels=ch)
        await lh.pick_up_tips(pair(6 + i), use_channels=ch)       # 팁 열 6~8: 묽히고 풀어서 옮기는 팁(열마다 새것)
    if wait_s:
        backend.wait(wait_s, "TrypLE 반응 (덱 위, 실온)")
    for i, names in enumerate(cols):
        wells = [plate.get_item(n) for n in names]
        if pad_h and i > 0:
            backend.wait(pad_h, "간격 맞추기")
        backend.note(f"배지로 묽히고 바로 풀어서 새 plate로 · {names[0]}·{names[1]}")
        await move(WASTE_CH[i], [m, m], wells, neutral_ul, FAST, FAST, 2.0, 14.0)
        for _ in range(mix_n):
            await move(WASTE_CH[i], wells, wells, 800.0, FAST, FAST, 1.0, 3.0)
        await move(WASTE_CH[i], wells, [new.get_item(n) for n in names], seed_ul, FAST, DISP_CELLS, 1.5, 14.0)
    await lh.return_tips()
    backend.note("끝: 새 plate를 인큐베이터로. 다음 날 배지를 갈아 남은 TrypLE을 없앤다")
    await lh.stop()
