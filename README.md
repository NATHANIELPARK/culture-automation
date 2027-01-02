# 배양 자동화 프로토콜과 시뮬레이터 (시리즈 Part 5)

기존 배양 자동화 기기에 올릴 코드를 미리 써 보고, 그 코드로 돌렸을 때 생기는 문제를 **기기를 사기 전에** 화면으로 확인하는 도구입니다.

- 화면: https://nathanielpark.github.io/culture-automation/
- 이어지는 작업: [colony-qc](https://github.com/NATHANIELPARK/colony-qc)(Part 1, 콜로니 판정) → [culture-assist](https://github.com/NATHANIELPARK/culture-assist)(Part 2, 계대 판단) → [qpcr-assist](https://github.com/NATHANIELPARK/qpcr-assist)(Part 3, qPCR 판정) → [ipsc-workbench](https://github.com/NATHANIELPARK/ipsc-workbench)(Part 4, 배치 기록과 프로토콜 생성) → 이 저장소(Part 5, 프로토콜을 돌렸을 때의 문제를 미리 보기)

**기기 없이 만든 모의 실행입니다. 실제 세포나 실제 기기로 검증한 결과가 아닙니다.**

## 무엇을 하나

| 화면 | 내용 | 실행 방식 |
|---|---|---|
| plate 로봇 작업 | 6-well 배지 교체, TrypLE 계대, 분석 시료 채취 | Opentrons Flex 프로토콜을 공식 시뮬레이터로 실행하고 그 기록을 재생 |
| 〃 | 같은 배지 교체를 Hamilton STAR 2채널로 | PyLabRobot 스크립트를 기록 전용 백엔드로 실행 |
| 생산 규모 · 바이오리액터 | 용기별 규모 비교, 교반식 바이오리액터 7일 공정, 계대·수확까지 생산 1회 | 계산 모델 |
| 분석 · qPCR plate | 96-well qPCR plate 구성과 교차 오염 점검 | Opentrons Flex 프로토콜 |
| 여러 날 일정 | 14일 동안 로봇 시간, 소모품, 사람 손이 필요한 날 | 위 결과를 읽어 계산 |

## 진짜, 추정, 가정

이 구분이 이 프로젝트에서 가장 중요합니다.

- **진짜**: 팁 순서, 흡인·분주 부피, 덱 위 좌표, 팁 용량 초과 같은 오류. Opentrons 시뮬레이터(opentrons 10.2.0)와 PyLabRobot(0.2.2)이 판정합니다.
- **추정**: 시간. 이동 1.2 s + 거리 ÷ 350 mm/s, 흡인·분주는 부피 ÷ 유속, 팁 집기 3.5 s로 계산했습니다. 기기에서 잰 값이 아닙니다. STAR 판도 같은 식을 써서 채널 수 차이만 보이게 했습니다.
- **가정**: 세포에 문제가 되는 기준(건조 60 s 주의·180 s 경보, 인큐베이터 밖 15분·30분, TrypLE 초과 1분·5분), 바이오리액터 모델의 속도 상수 전부, 회수율, 촬영 1.5분·계수 5분, 수율(100 mm dish D7에 8.0 × 10⁶개, 배양 경험값). 문헌 값이 아닙니다.
- **기준으로 둔 값**: 37 °C, CO₂ 5%(바이오리액터는 pH 7.2), 생존율 90%, 박리율 90%, 배지로 묽힌 뒤 원심분리로 TrypLE을 버릴 때까지 최대 10분(실무 기준, 원심분리 3~5분).
- **측정값**: 콜로니 QC 확률은 공개 H9 데이터에 대한 colony-qc 모델의 교차검증 예측값(`data/colony_qc_oof_preds.csv`)입니다. 박리율, 세포 수, 생존율은 시나리오에 적어 넣은 가상의 값입니다. 박리율을 이미지에서 재는 모델은 없습니다.

## 시뮬레이션에서 드러난 것

1. **작업 순서가 세포를 말립니다.** plate 4장의 배지를 전부 빼고 나서 넣으면 모든 well이 8~10분 말라 있습니다. well 하나씩 하면 24초입니다.
2. **팁을 아끼면 오염됩니다.** 폐액 팁 하나로 plate 4장을 돌면 plate 간 교차 오염, 팁 하나로 계대하면 DPBS 원액 오염, qPCR에서 시료마다 팁 하나를 쓰면 45 well 중 36 well이 오염됩니다.
3. **계대는 순서만 바꿔서는 안 풀리고, 간격을 맞춰야 풀립니다.** 한꺼번에 TrypLE를 넣으면 노출이 11~17분(목표 5분)이고, 하나씩 끝까지 하면 plate가 53분 동안 인큐베이터 밖에 있습니다. TrypLE를 넣은 간격 그대로 중화하도록 대기 시간을 계산해 넣으면, 단일 채널로도 26.5분에 6개 well 모두 5.0분이 됩니다(`ps_paced`). 처음에는 "단일 채널로는 두 조건을 함께 못 맞춘다"고 적었는데 틀린 결론이었습니다.
4. **확인하고 연장하는 방식은 촬영이 느리면 해롭습니다.** 박리 확인 한 번이 1.5분이면 연장 1회가 2.5분이 되어, 두 번 연장한 well은 TrypLE에 10분 노출됩니다.
5. **리액터 안의 세포 수로 크기를 정하면 모자랍니다.** 10¹⁰개 목표에 1 L(1 × 10⁷ cells/mL)로 잡으면 해리·세척 손실로 72%만 남습니다. 가정한 회수율에서는 1.4 L가 필요합니다.
6. **병목은 로봇이 아니라 사람입니다.** Flex는 인큐베이터와 연결돼 있지 않아 14일 중 13일은 사람이 plate를 옮겨야 합니다. 로봇은 가장 바쁜 날에도 4시간 안에 끝납니다.
7. **2채널은 시간을 절반 가까이 줄입니다.** plate 4장 배지 교체가 25.2분에서 14.0분으로 줄어듭니다(같은 시간 식 기준).

8. **원심분리를 거치는 계대는 인큐베이터 앞뒤의 작업 시간이 노출 시간을 잡아먹습니다.** 인큐베이터에 5분을 두면 실제 노출은 6.9~8.6분입니다. 6개 well 모두 5.0분으로 맞추려면 인큐베이터에는 1.4분만 둬야 합니다(`ps_spin`, `ps_spin_paced`). TrypLE 잔량은 0%이고(희석 방식은 3%), 대신 사람이 원심분리와 계수를 해야 합니다.
9. **노출 시간을 맞추면 묽어진 TrypLE 안에서 기다리는 시간이 늘어납니다.** 원액 노출만 보면 간격을 맞춘 방식이 가장 좋지만, 중화한 뒤 수거를 기다리는 시간까지 더하면 순위가 달라집니다. 6-well 1장 기준으로 세포가 TrypLE가 든 용액에 있던 시간은 하나씩 끝까지 6.2분, 간격 맞춘 중화 9.3~10.7분, 원심분리 방식 20.6~25.8분입니다(원심분리 방식은 수거와 원심분리가 끝날 때까지 25% 희석액에 15~19분). 화면의 "TrypLE 접촉 시간"에 원액과 희석액을 나눠 보여 줍니다. 농도×시간 환산값은 참고 지표이고 세포 반응을 검증한 값이 아닙니다.
10. **10분 기준은 순서를 바꾸고 well을 나눠야 지켜집니다.** 실무 기준은 배지로 묽힌 뒤 원심분리로 TrypLE을 버릴 때까지 10분입니다. 모든 well을 먼저 묽히고 나서 수거하면 16.9분입니다(`ps_spin_paced`). well마다 묽히고 바로 수거해도 6 well을 한 번에 하면 13.3분이고 노출도 7.1분으로 늘어납니다(`ps_spin_seq6`). 3 well을 한 묶음으로 하면 노출 5.0분, 버릴 때까지 7.0~9.5분입니다(`ps_spin_seq3`). 원심분리 5분에 옮기고 버리는 1분을 더한 값이고, 1분은 가정입니다. TrypLE을 버리지 않는 희석 계대 시나리오에는 이 기준과 다른 공정이라는 안내를 붙였습니다.
11. **사람의 순서를 옮기는 것보다 공정을 바꾸는 쪽이 빠릅니다.** 원심분리를 유지하면 사람이 튜브를 옮겨야 하고, 6 well을 두 번에 나눠야 10분 기준을 지킵니다. EDTA로 덩어리째 나누는 cluster 계대는 중화·원심분리·계수가 없습니다. 3 well씩 두 번 하면 20.6분에 끝나고, 사람 개입 0회, EDTA 접촉은 모든 well 4.6분(프로토콜 창 2~5분), 경보 0건입니다(`pc_3`). 6 well을 한 번에 하면 접촉이 9.5분으로 창을 벗어납니다(`pc_6`). 1채널로 well을 차례로 처리하는 한계는 그대로 남습니다. 세포 수를 세지 않고 비율로 나누므로 파종 밀도는 가정값이고, 덩어리 크기는 모델에 없습니다.
12. **채널이 여럿이면 팁을 바꿔 들 필요가 없어집니다.** 같은 cluster 계대를 Hamilton STAR 8채널로 옮기면 6 well을 한 번에 8.9분에 끝내고, EDTA 접촉은 모든 well 4.0분, 경보와 주의가 0건입니다(`star_pc`). Flex 1채널은 3 well씩 두 번에 20.6분입니다(`pc_3`). 차이는 두 가지에서 나옵니다. 한 열의 두 well을 동시에 처리하고, 폐액 팁 3쌍과 EDTA 팁 1쌍을 처음부터 들고 있어 팁 교체가 없습니다. 1채널에서는 well마다 팁을 네 번 바꿔 들었습니다. 시간은 Flex와 같은 식으로 추정한 값이고 STAR의 실제 속도가 아닙니다. 다른 채널이 팁을 든 채로 앞쪽 채널이 뒤쪽 well에 닿는지는 실제 기기에서 확인하지 못했습니다(채널 간 최소 간격 9 mm).
13. **single cell 계대도 채널이 여럿이면 묽힌 채로 기다리지 않습니다.** TrypLE 희석 계대를 STAR 8채널로 옮기면 13.0분에 끝나고, TrypLE 노출은 모든 well 5.0분, 묽힌 뒤 well을 떠날 때까지 최대 45초입니다(`star_ps`). Flex 1채널은 26.5분이고 묽힌 채로 4.3~5.7분을 기다렸습니다(`ps_paced`). 1채널은 모든 well을 먼저 묽혀야 노출 시간을 맞출 수 있었지만, 8채널은 옮길 팁 3쌍을 미리 들고 있어 열마다 묽히고 바로 옮깁니다. 새 well의 TrypLE 잔량(약 3%)은 공정이 같아서 그대로입니다. cluster 계대(8.9분)보다 느린 것은 DPBS 세척 2회와 pipetting 5회 때문입니다.
14. **같은 문제가 먼저 공개한 도구에도 있었습니다.** [ipsc-workbench](https://github.com/NATHANIELPARK/ipsc-workbench)가 만들던 프로토콜을 이 시뮬레이터에 넣으니 배지 교체에서 모든 well이 4~5분 비어 있었고, 수확에서는 마지막 well이 해리 시약에 22분 더 남았습니다. Opentrons 시뮬레이터는 오류 0건이었습니다. workbench v0.9.3에서 고쳤습니다.

개발 중에 시뮬레이터가 제 코드의 오류도 잡았습니다. 1,000 µL 팁으로 1,500 µL를 흡인하려던 것은 Opentrons가 실행을 거부했고, 폐액 팁 하나가 plate 사이를 오가던 것은 상태 모델이 잡았습니다.

## 기기에 연결하면 바로 되나

아니요.

| 부분 | 상태 | 남은 일 |
|---|---|---|
| Flex 프로토콜 | 올려서 실행할 수 있는 실제 코드 | 덱 위치 보정, 흡인 높이·유속 조정, 물로 시운전, 무균 환경, 측정값 입력을 위한 실행 분할 |
| STAR 스크립트 | PyLabRobot이 받아들이는 실제 코드 | 백엔드를 `STARBackend`로 바꾸고 덱·액체 설정을 기기에 맞춤. Tecan은 덱 정의부터 필요(실행해 보지 않음) |
| 측정값 판단 규칙 | 계산은 그대로 쓸 수 있음 | 현미경·cell counter에서 값을 받아 오는 연결 |
| 바이오리액터 | 모의와 판단 규칙뿐 | 실제 제어기와 통신하는 코드 |
| 일정 | 계산만 함 | 로봇을 실제로 시작시키는 연결 |

## 파일

| 파일 | 역할 |
|---|---|
| `protocols/ipsc_common.py` | Flex 프로토콜: 배지 교체(3가지 순서), TrypLE 계대(순서·팁 정책·측정 판단·시료 채취) |
| `protocols/qpcr_setup.py` | Flex 프로토콜: qPCR plate 구성 |
| `hamilton/media_change_star.py` | Hamilton STAR용 PyLabRobot 스크립트: 배지 교체(2채널 동시) |
| `hamilton/cluster_passage_star.py` | Hamilton STAR용 PyLabRobot 스크립트: cluster 계대(8채널, 팁 교체 없음) |
| `hamilton/single_passage_star.py` | Hamilton STAR용 PyLabRobot 스크립트: single cell 계대, TrypLE 희석(8채널, 팁 교체 없음) |
| `build.py`, `build_qpcr.py`, `build_star.py` | 프로토콜을 돌리고 실행 기록에 배양 상태 모델을 얹어 문제를 찾음 |
| `production.py` | 규모 비교, 바이오리액터 공정, 계대·수확, 판단 규칙(박리·생존율·접종) |
| `measure.py` | 콜로니 QC 확률 → 통과 / 보류 / 불량 |
| `schedule.py` | 14일 일정 |
| `viewer.html` | 화면(자료 파일은 `docs/`의 json) |

## 실행

Python 3.12가 필요합니다(opentrons가 3.13에서 설치되지 않았습니다).

```bash
git clone https://github.com/NATHANIELPARK/culture-automation && cd culture-automation
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
./build_all.sh          # 모든 시나리오 실행 후 docs 갱신
```

## 한계

- 실제 기기, 실제 세포로 돌려 본 적이 없습니다.
- 세포 반응(실제 박리율, 생존율, 콜로니 손상), 증발, 무균은 모델에 없습니다.
- 계대는 희석 방식과 원심분리 방식을 모두 구현했지만, 원심분리·재부유·계수는 사람이 하는 대기 시간(15분 가정)으로만 넣었고, TrypLE을 버리는 시각은 원심분리 시작 6분 뒤(원심분리 5분 + 1분 가정)로 봤습니다. 회수율 90%도 가정입니다.
- 노출 시간을 맞추는 대기 시간은 추정 시간으로 계산한 값입니다. 실제 기기에서는 물로 돌려 잰 시간으로 다시 계산해야 합니다. 중화한 뒤 수거를 기다리는 동안 세포가 묽어진 TrypLE에 있는 시간은 따로 평가하지 않았습니다.
- 생산 규모에 쓴 기준점(10 L 리액터에서 1회 10¹⁰개 이상)은 문헌의 한 사례이고, 업계 평균이 아닙니다.
- RNA 추출과 cDNA 합성은 범위 밖입니다.

## 참고

- Opentrons Python Protocol API: https://docs.opentrons.com/v2/
- PyLabRobot: https://docs.pylabrobot.org/
- Beers J. et al. (2012) Passaging and colony expansion of human pluripotent stem cells by enzyme-free dissociation in chemically defined culture conditions. *Nat Protoc*. (EDTA 계대: 헹굼 뒤 2~5분, 중화·원심분리 없음, 6-well 한 장 6~7분)
- Bioprocess Biosyst Eng (2016), doi:10.1007/s00449-016-1659-9. (CompacT SelecT에서 사람이 하는 원심분리 공정과 원심분리 없는 자동 공정 비교. Accutase, hiPSC 1개 세포주, 3 계대: 누적 분열 횟수 17.61 대 17.72, 비원심분리 쪽 생존율 94% 이상)
- Tristan C.A. et al. (2021) Robotic high-throughput biomanufacturing and functional differentiation of human pluripotent stem cells. *Stem Cell Reports*. (CompacT SelecT, EDTA 계대로 원심분리 단계를 없앰, 1:6 비율로 3일마다)
- Manstein F. et al. (2021) High density bioprocessing of human pluripotent stem cells by metabolic control and in silico modeling. *Stem Cells Transl Med*. (관류 150 mL, 3.5 × 10⁷ cells/mL)
- 콜로니 이미지 데이터: Mamaeva et al. 2022, Zenodo 7316404, CC BY 4.0
