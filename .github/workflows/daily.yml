name: daily-portfolio-kakao

on:
  schedule:
    # 1. 한국 주식 + 비트코인: 한국시간(KST) 평일(월~금) 오전 09:05 실행 (UTC 00:05)
    - cron: "5 0 * * 1-5"
    # 2. 미국 주식: 한국시간(KST) 화~토 오후 23:35 실행 (UTC 14:35, 미국 정규장 23:30 개장 직후)
    # ※ 미국 서머타임 기간(3월~11월)에는 "35 13 * * 2-6" (KST 22:35)로 조정하면 더 정확합니다.
    - cron: "35 14 * * 2-6"

  workflow_dispatch:        # 수동 실행(테스트)용
    inputs:
      market:
        description: "테스트할 시장 선택 (all, kr, us, btc)"
        required: true
        default: "all"
        type: choice
        options:
          - all
          - kr
          - us
          - btc

permissions:
  contents: write

jobs:
  send:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6

      - uses: actions/setup-python@v6
        with:
          python-version: "3.12"

      - run: pip install yfinance requests pandas

      - name: Run Market Alert & Build Web Dashboard
        run: |
          if [ "${{ github.event_name }}" == "workflow_dispatch" ]; then
            MARKET="${{ github.event.inputs.market }}"
          elif [ "${{ github.event.schedule }}" == "5 0 * * 1-5" ]; then
            python daily_summary.py --market kr
            MARKET="btc"
          else
            MARKET="us"
          fi
          python daily_summary.py --market "$MARKET"
        env:
          KAKAO_REST_API_KEY: ${{ secrets.KAKAO_REST_API_KEY }}
          KAKAO_REFRESH_TOKEN: ${{ secrets.KAKAO_REFRESH_TOKEN }}
          KAKAO_CLIENT_SECRET: ${{ secrets.KAKAO_CLIENT_SECRET }}

      - name: Commit & Push Updated Dashboard (docs/index.html)
        run: |
          git config --local user.email "github-actions[bot]@users.noreply.github.com"
          git config --local user.name "github-actions[bot]"
          git add docs/
          if ! git diff --staged --quiet; then
            git commit -m "chore: update real-time stock dashboard"
            git push
          fi
```
