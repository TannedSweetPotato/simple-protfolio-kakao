"""보유 주식 + 비트코인 보조지표 분석 카카오톡 전송 및 GitHub Pages용 실제 주가 대시보드(docs/index.html) 자동 생성."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

# (ID, 표시 이름, yfinance 티커, 통화)
HOLDINGS = [
    ("005930", "삼성전자", "005930.KS", "KRW"),
    ("000660", "SK하이닉스", "000660.KS", "KRW"),
    ("AXP", "AXP", "AXP", "USD"),
    ("GOOG", "GOOG", "GOOG", "USD"),
    ("NVDA", "NVDA", "NVDA", "USD"),
    ("PLTR", "PLTR", "PLTR", "USD"),
    ("TQQQ", "TQQQ", "TQQQ", "USD"),
    ("TSLA", "TSLA", "TSLA", "USD"),
    ("SPXL", "SPXL", "SPXL", "USD"),
]

KAKAO_TEXT_LIMIT = 195  # 카카오톡 기본 텍스트 템플릿 제한(200자) 안전선
KST = timezone(timedelta(hours=9))

# docs/index.html 자동 생성용 웹앱 HTML 템플릿 (실제 주가 JSON이 __REAL_DATA_JSON__ 위치에 자동 삽입됨)
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>실제 주가 기반 보유 10종목 백테스트 대시보드</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Pretendard:wght@400;500;600;700;800&display=swap');
        body {
            font-family: 'Pretendard', -apple-system, BlinkMacSystemFont, sans-serif;
            background-color: #0b1120;
            color: #f8fafc;
        }
        .glass-card {
            background: rgba(30, 41, 59, 0.65);
            backdrop-filter: blur(12px);
            border: 1px solid rgba(148, 163, 184, 0.14);
            border-radius: 1rem;
        }
        .stock-tab { transition: all 0.18s ease; }
        .stock-tab.active {
            background: linear-gradient(135deg, #2563eb, #1d4ed8);
            color: #ffffff;
            border-color: #60a5fa;
            box-shadow: 0 4px 14px rgba(37, 99, 235, 0.35);
        }
        ::-webkit-scrollbar { width: 6px; height: 6px; }
        ::-webkit-scrollbar-track { background: #0f172a; }
        ::-webkit-scrollbar-thumb { background: #334155; border-radius: 3px; }
    </style>
</head>
<body class="min-h-screen p-4 md:p-6 lg:p-8">
    <div class="max-w-7xl mx-auto space-y-6">
        <header class="flex flex-col lg:flex-row lg:items-center justify-between gap-4 border-b border-slate-800 pb-6">
            <div>
                <div class="flex flex-wrap items-center gap-2 mb-2">
                    <span class="px-2.5 py-0.5 text-xs font-bold bg-blue-500/20 text-blue-400 rounded-full border border-blue-500/30">
                        1회 매매 원금: 1,000만 원 고정
                    </span>
                    <span id="data-source-badge" class="px-2.5 py-0.5 text-xs font-bold bg-emerald-500/20 text-emerald-300 rounded-full border border-emerald-500/30">
                        ✅ 실제 시장 일봉 데이터 연동
                    </span>
                </div>
                <h1 class="text-2xl md:text-3xl font-extrabold tracking-tight text-white">
                    보유 10종목 실제 주가 1년 백테스트 대시보드
                </h1>
                <p class="text-xs md:text-sm text-slate-400 mt-1">
                    진입: 120선 돌파/20선 지지 + ADX≥24 + 거래량 1.3x↑ + RSI&lt;72 | 청산: 고점 대비 2×ATR 또는 20선/120선 이탈
                </p>
            </div>
            <div class="grid grid-cols-3 gap-3 bg-slate-900/90 p-3.5 rounded-2xl border border-slate-800">
                <div class="px-2">
                    <div class="text-[11px] text-slate-400 font-medium">10종목 합산 실현손익</div>
                    <div id="total-portfolio-pnl" class="text-base md:text-lg font-extrabold text-emerald-400 mt-0.5">-</div>
                </div>
                <div class="px-3 border-l border-slate-800">
                    <div class="text-[11px] text-slate-400 font-medium">종목당 평균 수익률</div>
                    <div id="avg-portfolio-return" class="text-base md:text-lg font-extrabold text-white mt-0.5">-</div>
                </div>
                <div class="px-2 border-l border-slate-800">
                    <div class="text-[11px] text-slate-400 font-medium">전체 평균 승률</div>
                    <div id="avg-portfolio-winrate" class="text-base md:text-lg font-extrabold text-blue-400 mt-0.5">-</div>
                </div>
            </div>
        </header>

        <section class="space-y-2">
            <div class="text-xs font-semibold text-slate-400">종목을 선택하면 실제 일봉 차트 위의 매수(▲)·매도(▼) 타점과 거래 내역이 표시됩니다</div>
            <div id="stock-tabs" class="grid grid-cols-2 sm:grid-cols-5 lg:grid-cols-10 gap-2"></div>
        </section>

        <section class="grid grid-cols-2 lg:grid-cols-4 gap-4">
            <div class="glass-card p-4">
                <div class="text-xs text-slate-400 font-medium">선택 종목 / 최근 실제 시세</div>
                <div id="kpi-name" class="text-lg font-bold text-white mt-1">-</div>
                <div id="kpi-bh" class="text-xs text-slate-400 mt-1">-</div>
            </div>
            <div class="glass-card p-4">
                <div class="text-xs text-slate-400 font-medium">전략 누적 수익금 (1천만원 기준)</div>
                <div id="kpi-pnl" class="text-xl font-extrabold mt-1">-</div>
                <div id="kpi-return-pct" class="text-xs font-semibold mt-1">-</div>
            </div>
            <div class="glass-card p-4">
                <div class="text-xs text-slate-400 font-medium">총 매매 횟수 및 승률</div>
                <div id="kpi-trades" class="text-xl font-extrabold text-white mt-1">-</div>
                <div id="kpi-winloss" class="text-xs text-slate-400 mt-1">-</div>
            </div>
            <div class="glass-card p-4">
                <div class="text-xs text-slate-400 font-medium">현재 포지션 상태</div>
                <div id="kpi-status" class="text-base font-bold mt-1">-</div>
                <div id="kpi-latest-ind" class="text-xs text-slate-400 mt-1">-</div>
            </div>
        </section>

        <div class="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <div class="lg:col-span-2 glass-card p-5 space-y-5">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <h2 class="font-bold text-base md:text-lg text-white">📈 실제 일봉 차트 & 매수(▲)·매도(▼) 타점</h2>
                    <div class="flex flex-wrap items-center gap-3 text-xs">
                        <span class="flex items-center gap-1"><span class="w-3 h-0.5 bg-slate-200 inline-block"></span>종가</span>
                        <span class="flex items-center gap-1"><span class="w-3 h-0.5 bg-amber-400 inline-block"></span>20일선</span>
                        <span class="flex items-center gap-1"><span class="w-3 h-0.5 bg-rose-500 inline-block"></span>120일선</span>
                        <span class="flex items-center gap-1 text-emerald-400 font-bold">▲ 매수</span>
                        <span class="flex items-center gap-1 text-rose-400 font-bold">▼ 매도</span>
                    </div>
                </div>
                <div class="h-72 md:h-80 w-full"><canvas id="mainPriceChart"></canvas></div>
                <div class="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3 border-t border-slate-800/80">
                    <div>
                        <div class="flex justify-between text-xs text-slate-400 mb-1">
                            <span class="font-semibold">RSI(14) & ADX(14) 추세강도</span>
                            <span>RSI 72/32 | ADX 24↑</span>
                        </div>
                        <div class="h-32 w-full"><canvas id="rsiSubChart"></canvas></div>
                    </div>
                    <div>
                        <div class="flex justify-between text-xs text-slate-400 mb-1">
                            <span class="font-semibold">거래량 비율 (20일 평균 대비)</span>
                            <span>돌파 기준 1.3x↑</span>
                        </div>
                        <div class="h-32 w-full"><canvas id="volSubChart"></canvas></div>
                    </div>
                </div>
            </div>
            <div class="glass-card p-5 flex flex-col max-h-[560px]">
                <div class="flex items-center justify-between pb-3 border-b border-slate-800">
                    <h3 class="font-bold text-base text-white">🧾 건별 매매 타점 & 손익 내역</h3>
                    <span class="text-xs text-slate-400">건당 1,000만원</span>
                </div>
                <div id="trade-history-list" class="flex-1 overflow-y-auto space-y-3 mt-3 pr-1"></div>
            </div>
        </div>

        <section class="glass-card p-5 overflow-x-auto">
            <div class="flex items-center justify-between mb-4">
                <h3 class="font-bold text-base md:text-lg text-white">📋 보유 10종목 1년 백테스트 종합 비교표 (1회 1,000만 원 기준)</h3>
                <span class="text-xs text-slate-400">행을 클릭하면 해당 종목 차트로 전환됩니다</span>
            </div>
            <table class="w-full text-left border-collapse text-sm">
                <thead>
                    <tr class="border-b border-slate-800 text-slate-400 text-xs">
                        <th class="py-3 px-3">종목명</th>
                        <th class="py-3 px-3 text-right">최근 실제 종가</th>
                        <th class="py-3 px-3 text-center">매매 횟수</th>
                        <th class="py-3 px-3 text-center">승률</th>
                        <th class="py-3 px-3 text-right">전략 누적손익</th>
                        <th class="py-3 px-3 text-right">전략 수익률</th>
                        <th class="py-3 px-3 text-right">단순 보유(1년)</th>
                        <th class="py-3 px-3 text-center">현재 상태</th>
                    </tr>
                </thead>
                <tbody id="summary-table-body" class="divide-y divide-slate-800/60"></tbody>
            </table>
        </section>
    </div>

    <script>
        const INVEST_UNIT = 10000000;
        const EMBEDDED_REAL_DATA = __REAL_DATA_JSON__;

        function fmtKRW(val) {
            const sign = val > 0 ? '+' : val < 0 ? '-' : '';
            const absMan = Math.round(Math.abs(val) / 10000);
            return `${sign}${absMan.toLocaleString()}만 원`;
        }

        function fmtAssetPrice(price, market) {
            return market === 'KRW'
                ? `${Math.round(price).toLocaleString()}원`
                : `$${Number(price).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
        }

        function runBacktestForStock(stock) {
            const { dates, prices, ma20, ma120, rsi, adx14, atr14, volumes, market } = stock;
            const totalDays = prices.length;
            const trades = [];
            let inPosition = false, entryPrice = 0, entryDate = '', entryIdx = -1, entryReason = '', highestSinceEntry = 0;

            for (let i = 25; i < totalDays; i++) {
                const p = prices[i], pPrev = prices[i - 1];
                const m120 = ma120[i], m120Prev = ma120[i - 1];
                const m20 = ma20[i], m20Prev = ma20[i - 1];
                const isMa20Up = m20 > m20Prev;
                const adxVal = adx14[i], atrVal = atr14[i], r = rsi[i], v = volumes[i];

                if (!inPosition) {
                    const trendBreakoutBuy = (pPrev <= m120Prev && p > m120) && isMa20Up && adxVal >= 24 && v >= 1.3 && r < 72;
                    const ma20PullbackBuy = (p > m120 && m20 > m120 && isMa20Up) && (pPrev <= m20Prev * 1.01 && p > m20) && adxVal >= 24 && v >= 1.3 && r < 72;
                    const oversoldBounceBuy = r <= 32 && v >= 1.4 && p > pPrev;

                    if (trendBreakoutBuy || ma20PullbackBuy || oversoldBounceBuy) {
                        inPosition = true;
                        entryPrice = p; entryDate = dates[i]; entryIdx = i; highestSinceEntry = p;
                        entryReason = trendBreakoutBuy ? `120선 돌파+20선↑+ADX ${adxVal}+거래 ${v}x`
                            : ma20PullbackBuy ? `20선 눌림지지+ADX ${adxVal}+거래 ${v}x`
                            : `과매도 반등+거래 ${v}x (RSI:${r})`;
                    }
                } else {
                    if (p > highestSinceEntry) highestSinceEntry = p;
                    const holdDays = i - entryIdx;
                    const currReturnPct = ((p / entryPrice) - 1) * 100;
                    const atrTrailingStopPrice = highestSinceEntry - (2 * atrVal);

                    const atrExit = (p < atrTrailingStopPrice) && holdDays >= 2;
                    const ma20Exit = (pPrev >= m20Prev && p < m20) && holdDays >= 3;
                    const ma120Exit = (pPrev >= m120Prev && p < m120) && holdDays >= 3;

                    if (atrExit || ma20Exit || ma120Exit) {
                        const pnl = Math.round(INVEST_UNIT * (currReturnPct / 100));
                        const exitReason = atrExit ? `고점 대비 2×ATR 청산 (ATR:${fmtAssetPrice(atrVal, market)})`
                            : ma20Exit ? `20일선 하향 이탈 청산 (20MA:${fmtAssetPrice(m20, market)})`
                            : `120일선 하향 이탈 청산 (120MA:${fmtAssetPrice(m120, market)})`;

                        trades.push({
                            buyDate: entryDate, buyIdx: entryIdx, buyPrice: entryPrice, buyReason: entryReason,
                            sellDate: dates[i], sellIdx: i, sellPrice: p, sellReason: exitReason,
                            returnPct: Number(currReturnPct.toFixed(2)), pnl, status: 'CLOSED'
                        });
                        inPosition = false;
                    }
                }
            }

            if (inPosition) {
                const lastIdx = totalDays - 1, lastPrice = prices[lastIdx];
                const currReturnPct = ((lastPrice / entryPrice) - 1) * 100;
                const pnl = Math.round(INVEST_UNIT * (currReturnPct / 100));
                trades.push({
                    buyDate: entryDate, buyIdx: entryIdx, buyPrice: entryPrice, buyReason: entryReason,
                    sellDate: `${dates[lastIdx]} (보유중)`, sellIdx: lastIdx, sellPrice: lastPrice,
                    sellReason: '현재 포지션 유지 중', returnPct: Number(currReturnPct.toFixed(2)), pnl, status: 'OPEN'
                });
            }

            const totalPnl = trades.reduce((acc, t) => acc + t.pnl, 0);
            const totalReturnPct = (totalPnl / INVEST_UNIT) * 100;
            const buyAndHoldPct = ((prices[totalDays - 1] / prices[0]) - 1) * 100;
            const wins = trades.filter(t => t.pnl > 0).length;
            const losses = trades.filter(t => t.pnl <= 0).length;
            const winRate = trades.length > 0 ? Math.round((wins / trades.length) * 100) : 0;

            return {
                ...stock, trades, totalPnl,
                totalReturnPct: Number(totalReturnPct.toFixed(1)),
                buyAndHoldPct: Number(buyAndHoldPct.toFixed(1)),
                wins, losses, winRate, isHoldingNow: inPosition
            };
        }

        let ALL_RESULTS = [], mainChart, rsiSubChart, volSubChart;

        function initCharts() {
            const commonGrid = { color: 'rgba(148, 163, 184, 0.08)' };
            const commonTick = { color: '#94a3b8', font: { size: 10 } };

            mainChart = new Chart(document.getElementById('mainPriceChart'), {
                type: 'line',
                data: {
                    labels: [],
                    datasets: [
                        { label: '종가', data: [], borderColor: '#f8fafc', backgroundColor: 'rgba(59, 130, 246, 0.08)', fill: true, borderWidth: 2, pointRadius: 0, tension: 0.15, order: 3 },
                        { label: '20일선', data: [], borderColor: '#fbbf24', borderWidth: 1.5, borderDash: [4, 4], pointRadius: 0, tension: 0.2, order: 2 },
                        { label: '120일선', data: [], borderColor: '#f43f5e', borderWidth: 2, pointRadius: 0, tension: 0.2, order: 1 },
                        { label: '매수 (1천만원)', data: [], borderColor: '#10b981', backgroundColor: '#10b981', pointBorderColor: '#ffffff', pointBorderWidth: 1.5, pointStyle: 'triangle', pointRadius: 9, pointHoverRadius: 12, showLine: false, spanGaps: false, order: 0 },
                        { label: '매도 (청산)', data: [], borderColor: '#f43f5e', backgroundColor: '#f43f5e', pointBorderColor: '#ffffff', pointBorderWidth: 1.5, pointStyle: 'triangle', rotation: 180, pointRadius: 9, pointHoverRadius: 12, showLine: false, spanGaps: false, order: 0 }
                    ]
                },
                options: {
                    responsive: true, maintainAspectRatio: false,
                    interaction: { mode: 'index', intersect: false },
                    plugins: { legend: { display: false } },
                    scales: { x: { grid: commonGrid, ticks: { ...commonTick, maxTicksLimit: 10 } }, y: { grid: commonGrid, ticks: commonTick } }
                }
            });

            rsiSubChart = new Chart(document.getElementById('rsiSubChart'), {
                type: 'line',
                data: {
                    labels: [],
                    datasets: [
                        { label: 'RSI(14)', data: [], borderColor: '#c084fc', borderWidth: 1.8, pointRadius: 0, tension: 0.2 },
                        { label: 'ADX(14)', data: [], borderColor: '#38bdf8', borderWidth: 1.5, pointRadius: 0, tension: 0.2 }
                    ]
                },
                options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { display: false }, y: { min: 10, max: 90, grid: commonGrid, ticks: { ...commonTick, stepSize: 30 } } } }
            });

            volSubChart = new Chart(document.getElementById('volSubChart'), {
                type: 'bar',
                data: { labels: [], datasets: [{ label: '거래량배수', data: [], backgroundColor: [], borderRadius: 2 }] },
                options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { display: false }, y: { min: 0, max: 3.5, grid: commonGrid, ticks: commonTick } } }
            });
        }

        function renderGlobalSummary() {
            const totalPnl = ALL_RESULTS.reduce((acc, item) => acc + item.totalPnl, 0);
            const avgReturn = ALL_RESULTS.reduce((acc, item) => acc + item.totalReturnPct, 0) / ALL_RESULTS.length;
            const totalTrades = ALL_RESULTS.reduce((acc, item) => acc + item.trades.length, 0);
            const totalWins = ALL_RESULTS.reduce((acc, item) => acc + item.wins, 0);
            const avgWinRate = totalTrades > 0 ? Math.round((totalWins / totalTrades) * 100) : 0;

            const totalPnlEl = document.getElementById('total-portfolio-pnl');
            totalPnlEl.innerText = fmtKRW(totalPnl);
            totalPnlEl.className = `text-base md:text-lg font-extrabold mt-0.5 ${totalPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`;

            const avgRetEl = document.getElementById('avg-portfolio-return');
            avgRetEl.innerText = `${avgReturn >= 0 ? '+' : ''}${avgReturn.toFixed(1)}%`;
            avgRetEl.className = `text-base md:text-lg font-extrabold mt-0.5 ${avgReturn >= 0 ? 'text-emerald-400' : 'text-rose-400'}`;

            document.getElementById('avg-portfolio-winrate').innerText = `${avgWinRate}% (${totalWins}승/${totalTrades}전)`;

            document.getElementById('stock-tabs').innerHTML = ALL_RESULTS.map(item => `
                <button onclick="selectStock('${item.id}')" id="tab-${item.id}" class="stock-tab glass-card p-2.5 text-left hover:border-slate-500 flex flex-col justify-between">
                    <div class="flex items-center justify-between w-full">
                        <span class="font-bold text-xs truncate">${item.name}</span>
                        <span class="text-[10px] px-1.5 py-0.5 rounded ${item.totalPnl >= 0 ? 'bg-emerald-500/20 text-emerald-300' : 'bg-rose-500/20 text-rose-300'} font-bold">
                            ${item.totalReturnPct >= 0 ? '+' : ''}${item.totalReturnPct}%
                        </span>
                    </div>
                    <div class="text-[11px] text-slate-400 mt-1">${item.trades.length}회 · 승률 ${item.winRate}%</div>
                </button>
            `).join('');

            document.getElementById('summary-table-body').innerHTML = ALL_RESULTS.map(item => {
                const lastP = item.prices[item.prices.length - 1];
                return `
                    <tr onclick="selectStock('${item.id}')" class="hover:bg-slate-800/60 cursor-pointer transition-colors">
                        <td class="py-3 px-3 font-bold text-white">${item.name} <span class="text-xs text-slate-400 font-normal">(${item.ticker})</span></td>
                        <td class="py-3 px-3 text-right font-mono text-slate-200">${fmtAssetPrice(lastP, item.market)}</td>
                        <td class="py-3 px-3 text-center text-slate-300">${item.trades.length}회</td>
                        <td class="py-3 px-3 text-center font-semibold text-blue-400">${item.winRate}%</td>
                        <td class="py-3 px-3 text-right font-bold ${item.totalPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}">${fmtKRW(item.totalPnl)}</td>
                        <td class="py-3 px-3 text-right font-bold ${item.totalReturnPct >= 0 ? 'text-emerald-400' : 'text-rose-400'}">${item.totalReturnPct >= 0 ? '+' : ''}${item.totalReturnPct}%</td>
                        <td class="py-3 px-3 text-right text-slate-400">${item.buyAndHoldPct >= 0 ? '+' : ''}${item.buyAndHoldPct}%</td>
                        <td class="py-3 px-3 text-center">
                            <span class="px-2 py-0.5 text-[11px] font-bold rounded-full ${item.isHoldingNow ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30' : 'bg-slate-700/60 text-slate-300'}">
                                ${item.isHoldingNow ? '보유중' : '현금관망'}
                            </span>
                        </td>
                    </tr>
                `;
            }).join('');
        }

        function selectStock(stockId) {
            const data = ALL_RESULTS.find(s => s.id === stockId);
            if (!data) return;

            document.querySelectorAll('.stock-tab').forEach(el => el.classList.remove('active'));
            const activeTab = document.getElementById(`tab-${stockId}`);
            if (activeTab) activeTab.classList.add('active');

            document.getElementById('kpi-name').innerText = `${data.name} (${data.ticker})`;
            const latestPrice = data.prices[data.prices.length - 1];
            document.getElementById('kpi-bh').innerText = `최근가: ${fmtAssetPrice(latestPrice, data.market)} | 단순보유: ${data.buyAndHoldPct > 0 ? '+' : ''}${data.buyAndHoldPct}%`;

            const pnlEl = document.getElementById('kpi-pnl');
            pnlEl.innerText = fmtKRW(data.totalPnl);
            pnlEl.className = `text-xl font-extrabold mt-1 ${data.totalPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`;

            const retEl = document.getElementById('kpi-return-pct');
            retEl.innerText = `원금 1천만원 대비 누적 ${data.totalReturnPct >= 0 ? '+' : ''}${data.totalReturnPct}%`;
            retEl.className = `text-xs font-semibold mt-1 ${data.totalReturnPct >= 0 ? 'text-emerald-400' : 'text-rose-400'}`;

            document.getElementById('kpi-trades').innerText = `총 ${data.trades.length}회 매매 (승률 ${data.winRate}%)`;
            document.getElementById('kpi-winloss').innerText = `익절 ${data.wins}건 / 손절 ${data.losses}건`;

            const statusEl = document.getElementById('kpi-status');
            statusEl.innerText = data.isHoldingNow ? '✅ 현재 포지션 보유 중' : '⏸️ 현재 현금 관망 중';
            statusEl.className = `text-base font-bold mt-1 ${data.isHoldingNow ? 'text-emerald-400' : 'text-slate-300'}`;

            const lastIdx = data.prices.length - 1;
            document.getElementById('kpi-latest-ind').innerText = `RSI: ${data.rsi[lastIdx]} | ADX: ${data.adx14[lastIdx]} | 거래: ${data.volumes[lastIdx]}x`;

            const buyPoints = Array(data.dates.length).fill(null);
            const sellPoints = Array(data.dates.length).fill(null);
            data.trades.forEach(t => {
                if (t.buyIdx >= 0) buyPoints[t.buyIdx] = t.buyPrice;
                if (t.status === 'CLOSED' && t.sellIdx >= 0) sellPoints[t.sellIdx] = t.sellPrice;
            });

            mainChart.data.labels = data.dates;
            mainChart.data.datasets[0].data = data.prices;
            mainChart.data.datasets[1].data = data.ma20;
            mainChart.data.datasets[2].data = data.ma120;
            mainChart.data.datasets[3].data = buyPoints;
            mainChart.data.datasets[4].data = sellPoints;
            mainChart.update();

            rsiSubChart.data.labels = data.dates;
            rsiSubChart.data.datasets[0].data = data.rsi;
            rsiSubChart.data.datasets[1].data = data.adx14;
            rsiSubChart.update();

            volSubChart.data.labels = data.dates;
            volSubChart.data.datasets[0].data = data.volumes;
            volSubChart.data.datasets[0].backgroundColor = data.volumes.map(v => v >= 1.3 ? '#34d399' : '#475569');
            volSubChart.update();

            const listEl = document.getElementById('trade-history-list');
            if (data.trades.length === 0) {
                listEl.innerHTML = `<div class="text-center text-slate-400 text-xs py-10">조건을 충족한 매매 신호가 없었습니다.</div>`;
            } else {
                listEl.innerHTML = data.trades.map((t, idx) => `
                    <div class="p-3 rounded-xl bg-slate-900/80 border ${t.pnl >= 0 ? 'border-emerald-500/25' : 'border-rose-500/25'} space-y-1.5">
                        <div class="flex items-center justify-between">
                            <span class="text-xs font-bold text-slate-300">#${idx + 1}차 매매</span>
                            <span class="text-xs font-extrabold px-2 py-0.5 rounded ${t.pnl >= 0 ? 'bg-emerald-500/20 text-emerald-300' : 'bg-rose-500/20 text-rose-300'}">
                                ${fmtKRW(t.pnl)} (${t.returnPct >= 0 ? '+' : ''}${t.returnPct}%)
                            </span>
                        </div>
                        <div class="text-xs space-y-1 pt-1">
                            <div class="flex justify-between text-emerald-400">
                                <span>▲ 매수: ${t.buyDate}</span>
                                <span class="font-mono font-bold">${fmtAssetPrice(t.buyPrice, data.market)}</span>
                            </div>
                            <div class="text-[11px] text-slate-400 pl-3">사유: ${t.buyReason}</div>
                            <div class="flex justify-between ${t.status === 'OPEN' ? 'text-amber-300' : 'text-rose-400'} pt-0.5">
                                <span>▼ 매도: ${t.sellDate}</span>
                                <span class="font-mono font-bold">${fmtAssetPrice(t.sellPrice, data.market)}</span>
                            </div>
                            <div class="text-[11px] text-slate-400 pl-3">사유: ${t.sellReason}</div>
                        </div>
                    </div>
                `).join('');
            }
        }

        window.addEventListener('DOMContentLoaded', () => {
            initCharts();
            const badge = document.getElementById('data-source-badge');
            if (EMBEDDED_REAL_DATA && EMBEDDED_REAL_DATA.stocks && EMBEDDED_REAL_DATA.stocks.length > 0) {
                badge.innerText = `✅ 실제 시장 일봉 연동 완료 (${EMBEDDED_REAL_DATA.updatedAt})`;
                ALL_RESULTS = EMBEDDED_REAL_DATA.stocks.map(s => runBacktestForStock(s));
                renderGlobalSummary();
                selectStock(ALL_RESULTS[0].id);
            }
        });
    </script>
</body>
</html>
"""


def get_dashboard_url() -> str:
    """GitHub Actions 환경변수에서 본인 리포지토리의 GitHub Pages 주소를 자동 조합"""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, repo_name = repo.split("/", 1)
        return f"https://{owner}.github.io/{repo_name}/"
    return "https://finance.yahoo.com"


def arrow(pct: float) -> str:
    return "▲" if pct > 0 else "▼" if pct < 0 else "-"


def fmt_price(price: float, currency: str) -> str:
    return f"{price:,.0f}원" if currency == "KRW" else f"${price:,.2f}"


def fmt_price_diff(diff: float, currency: str) -> str:
    sign = "+" if diff >= 0 else "-"
    abs_val = abs(diff)
    return f"{sign}{abs_val:,.0f}원" if currency == "KRW" else f"{sign}${abs_val:,.2f}"


def calc_rsi_series(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss
    return (100 - (100 / (1 + rs))).fillna(50)


def calc_atr_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    return tr.rolling(window=period, min_periods=1).mean()


def calc_adx_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    atr = calc_atr_series(high, low, close, period).replace(0, 1e-9)
    plus_di = 100 * (plus_dm.ewm(alpha=1 / period, min_periods=period).mean() / atr)
    minus_di = 100 * (minus_dm.ewm(alpha=1 / period, min_periods=period).mean() / atr)
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)).fillna(20)
    return dx.ewm(alpha=1 / period, min_periods=period).mean().fillna(20)


def analyze_indicators(
    last: float, prev: float, ma120_curr: float, ma120_prev: float,
    ma20_curr: float, ma20_prev: float, rsi: float, vol_ratio: float,
    adx: float, atr: float, currency: str,
) -> str:
    diff_120_pct = (last / ma120_curr - 1) * 100
    diff_120_amt = last - ma120_curr
    is_bull_align = last > ma20_curr > ma120_curr
    is_ma20_up = ma20_curr > ma20_prev

    if prev <= ma120_prev and last > ma120_curr:
        if vol_ratio >= 1.3 and adx >= 24 and rsi < 72 and is_ma20_up:
            action = "✅ 매수 타이밍입니다!"
            summary = "120선 돌파+거래량/ADX 추세 모두 충족! 적극 진입 구간"
        elif rsi >= 72:
            action = "⏸️ 관망 (단기 과열)"
            summary = "120선은 돌파했으나 RSI 과열(72↑), 눌림목 대기"
        else:
            action = "👀 분할 매수 / 관망"
            summary = "120선 돌파했으나 거래량(1.3x↑) 또는 추세강도(ADX 24↑) 보강 필요"
    elif prev >= ma120_prev and last < ma120_curr:
        action = "🚨 매도 타이밍입니다!"
        summary = "120일 생명선 하향 이탈! 리스크 관리 및 현금화 권장"
    elif last > ma120_curr:
        if is_bull_align and vol_ratio >= 1.3 and adx >= 24 and rsi < 72:
            action = "✅ 매수 / 추세 보유 타이밍입니다!"
            summary = "20·120선 정배열 상승 + 강한 추세(ADX)·수급 유입"
        elif rsi >= 75:
            action = "💰 분할 매도(익절) 타이밍입니다!"
            summary = "단기 과열권(RSI 75↑) 도달, 일부 수익 실현 검토"
        elif last < ma20_curr:
            action = "⚠️ 비중 축소 / 관망 타이밍입니다!"
            summary = "120선 위이나 20일선 단기 이탈, 재안착 확인 필요"
        else:
            action = "✊ 보유 유지 (관망)"
            summary = "정배열 상승 추세 순항 중, 손절선(2×ATR) 지키며 홀딩"
    else:
        if rsi <= 32 and vol_ratio >= 1.4 and last > prev:
            action = "💎 단기 반등 매수 검토 (역추세)"
            summary = "과매도권(RSI 32↓) 저가 매수 거래량 유입, 짧은 반등 노림"
        else:
            action = "🛑 매도 / 현금 관망 타이밍입니다!"
            summary = "120선 아래 약세 구간, 120선 안착 전까지 관망 유지"

    pos_str = "위" if diff_120_pct >= 0 else "아래"
    stop_price = last - (2 * atr)
    basis = (
        f"• 120선({fmt_price(ma120_curr, currency)}): {abs(diff_120_pct):.1f}% {pos_str} ({fmt_price_diff(diff_120_amt, currency)})\n"
        f"• 추세/모멘텀: {'20선위' if last > ma20_curr else '20선아래'} | ADX {adx:.0f}(기준24↑) | RSI {rsi:.0f}(72↑과열/32↓침체)\n"
        f"• 거래량: {vol_ratio:.1f}x(기준1.3x↑) | 손절기준(2ATR): {fmt_price(stop_price, currency)}"
    )
    return f"👉 {action}\n📝 요약: {summary}\n{basis}"


def fetch_stock_dataset(stock_id: str, name: str, ticker: str, currency: str) -> dict | None:
    """Yahoo Finance Chart API 직접 호출 우선 + yfinance 백업으로 100% 실제 일봉 시세 확보"""
    try:
        dates, closes, highs, lows, volumes = None, None, None, None, None

        # 1차 시도: Yahoo Finance v8 Chart API 직접 호출 (GitHub Actions IP 차단 우회 헤더 포함)
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
            res = requests.get(url, params={"range": "1y", "interval": "1d"}, headers=headers, timeout=12)
            if res.ok:
                result = res.json()["chart"]["result"][0]
                timestamps = result["timestamp"]
                quote = result["indicators"]["quote"][0]
                rows = []
                for ts, c, h, l, v in zip(timestamps, quote["close"], quote["high"], quote["low"], quote["volume"]):
                    if c is not None:
                        dt_str = datetime.fromtimestamp(ts, tz=KST).strftime("%Y-%m-%d")
                        rows.append((dt_str, float(c), float(h or c), float(l or c), float(v or 0)))
                if len(rows) >= 121:
                    dates = [r[0] for r in rows]
                    closes = pd.Series([r[1] for r in rows])
                    highs = pd.Series([r[2] for r in rows])
                    lows = pd.Series([r[3] for r in rows])
                    volumes = pd.Series([r[4] for r in rows])
        except Exception as api_err:
            print(f"[info] {ticker} chart API fallback to yfinance: {api_err}", file=sys.stderr)

        # 2차 백업: yfinance 다운로드
        if closes is None or len(closes) < 121:
            hist = yf.download(ticker, period="1y", interval="1d", progress=False, auto_adjust=True)
            if isinstance(hist.columns, pd.MultiIndex):
                hist.columns = hist.columns.get_level_values(0)
            hist = hist.dropna(subset=["Close"])
            if len(hist) < 121:
                print(f"[warn] {ticker}: 데이터 부족 ({len(hist)}일)", file=sys.stderr)
                return None
            dates = [idx.strftime("%Y-%m-%d") for idx in hist.index]
            closes = hist["Close"].reset_index(drop=True)
            highs = hist["High"].reset_index(drop=True)
            lows = hist["Low"].reset_index(drop=True)
            volumes = hist["Volume"].reset_index(drop=True)

        ma120 = closes.rolling(window=120).mean().bfill()
        ma20 = closes.rolling(window=20).mean().bfill()
        rsi = calc_rsi_series(closes, 14)
        atr14 = calc_atr_series(highs, lows, closes, 14)
        adx14 = calc_adx_series(highs, lows, closes, 14)
        vol_avg20 = volumes.rolling(window=20, min_periods=1).mean().replace(0, 1)
        vol_ratio_series = (volumes / vol_avg20).fillna(1.0)

        last, prev = float(closes.iloc[-1]), float(closes.iloc[-2])
        pct = (last / prev - 1) * 100

        kakao_info = analyze_indicators(
            last=last, prev=prev, ma120_curr=float(ma120.iloc[-1]), ma120_prev=float(ma120.iloc[-2]),
            ma20_curr=float(ma20.iloc[-1]), ma20_prev=float(ma20.iloc[-2]),
            rsi=float(rsi.iloc[-1]), vol_ratio=float(vol_ratio_series.iloc[-1]),
            adx=float(adx14.iloc[-1]), atr=float(atr14.iloc[-1]), currency=currency,
        )
        kakao_text = f"■ {name} {fmt_price(last, currency)} ({arrow(pct)}{abs(pct):.1f}%)\n{kakao_info}"

        round_fn = (lambda v: int(round(v))) if currency == "KRW" else (lambda v: round(float(v), 2))
        return {
            "id": stock_id, "name": name, "ticker": ticker, "market": currency, "kakao_text": kakao_text,
            "dates": dates, "prices": [round_fn(v) for v in closes],
            "ma20": [round_fn(v) for v in ma20], "ma120": [round_fn(v) for v in ma120],
            "rsi": [int(round(v)) for v in rsi], "adx14": [int(round(v)) for v in adx14],
            "atr14": [round_fn(v) for v in atr14], "volumes": [round(float(v), 2) for v in vol_ratio_series],
        }
    except Exception as e:
        print(f"[warn] {ticker}: {e}", file=sys.stderr)
        return None


def fetch_btc_dataset() -> dict | None:
    try:
        ticker_res = requests.get("https://api.upbit.com/v1/ticker", params={"markets": "KRW-BTC"}, timeout=10)
        ticker_res.raise_for_status()
        t_data = ticker_res.json()[0]
        last = float(t_data["trade_price"])
        pct = float(t_data["signed_change_rate"]) * 100

        candle_res = requests.get("https://api.upbit.com/v1/candles/days", params={"market": "KRW-BTC", "count": 200}, timeout=10)
        candle_res.raise_for_status()
        candles = list(reversed(candle_res.json()))

        dates = [c["candle_date_time_kst"][:10] for c in candles]
        closes = pd.Series([float(c["trade_price"]) for c in candles])
        highs = pd.Series([float(c["high_price"]) for c in candles])
        lows = pd.Series([float(c["low_price"]) for c in candles])
        volumes = pd.Series([float(c["candle_acc_trade_volume"]) for c in candles])
        closes.iloc[-1] = last

        ma120 = closes.rolling(window=120).mean().bfill()
        ma20 = closes.rolling(window=20).mean().bfill()
        rsi = calc_rsi_series(closes, 14)
        atr14 = calc_atr_series(highs, lows, closes, 14)
        adx14 = calc_adx_series(highs, lows, closes, 14)
        vol_avg20 = volumes.rolling(window=20, min_periods=1).mean().replace(0, 1)
        vol_ratio_series = (volumes / vol_avg20).fillna(1.0)

        kakao_info = analyze_indicators(
            last=last, prev=float(closes.iloc[-2]), ma120_curr=float(ma120.iloc[-1]), ma120_prev=float(ma120.iloc[-2]),
            ma20_curr=float(ma20.iloc[-1]), ma20_prev=float(ma20.iloc[-2]),
            rsi=float(rsi.iloc[-1]), vol_ratio=float(vol_ratio_series.iloc[-1]),
            adx=float(adx14.iloc[-1]), atr=float(atr14.iloc[-1]), currency="KRW",
        )
        kakao_text = f"■ BTC {last:,.0f}원 ({arrow(pct)}{abs(pct):.1f}%)\n{kakao_info}"

        return {
            "id": "BTC", "name": "비트코인(BTC)", "ticker": "KRW-BTC", "market": "KRW", "kakao_text": kakao_text,
            "dates": dates, "prices": [int(round(v)) for v in closes],
            "ma20": [int(round(v)) for v in ma20], "ma120": [int(round(v)) for v in ma120],
            "rsi": [int(round(v)) for v in rsi], "adx14": [int(round(v)) for v in adx14],
            "atr14": [int(round(v)) for v in atr14], "volumes": [round(float(v), 2) for v in vol_ratio_series],
        }
    except Exception as e:
        print(f"[warn] BTC: {e}", file=sys.stderr)
        return None


def update_web_dashboard(all_datasets: list[dict]) -> None:
    """docs 폴더 및 docs/index.html 파일을 자동 생성/갱신하여 실제 시세 JSON 주입"""
    html_path = Path("docs/index.html")
    html_path.parent.mkdir(parents=True, exist_ok=True)

    updated_at = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    payload = {
        "updatedAt": updated_at,
        "stocks": [{k: v for k, v in d.items() if k != "kakao_text"} for d in all_datasets],
    }
    json_str = json.dumps(payload, ensure_ascii=False)
    rendered_html = HTML_TEMPLATE.replace("__REAL_DATA_JSON__", json_str)
    html_path.write_text(rendered_html, encoding="utf-8")
def build_messages(datasets_by_id: dict[str, dict], dashboard_url: str, market: str = "all") -> list[str]:
    sections = []
    if market in ("all", "kr"):
        kr_items = [datasets_by_id[h[0]]["kakao_text"] if h[0] in datasets_by_id else f"{h[1]} 조회 실패" for h in HOLDINGS if h[2] == "KRW"]
        sections.append(("[한국 주식]", kr_items))
    if market in ("all", "us"):
        us_items = [datasets_by_id[h[0]]["kakao_text"] if h[0] in datasets_by_id else f"{h[1]} 조회 실패" for h in HOLDINGS if h[2] == "USD"]
        sections.append(("[미국 주식]", us_items))
    if market in ("all", "btc"):
        btc_item = datasets_by_id["BTC"]["kakao_text"] if "BTC" in datasets_by_id else "BTC 조회 실패"
        sections.append(("[비트코인]", [btc_item]))

    messages, cur = [], ""
    for header, items in sections:
        for idx, item in enumerate(items):
            prefix = f"{header}\n" if idx == 0 else f"{header}(계속)\n"
            block = prefix + item
            if cur and len(cur) + 2 + len(block) > KAKAO_TEXT_LIMIT:
                messages.append(cur)
                cur = block
            elif not cur:
                cur = block
            else:
                candidate = f"{cur}\n\n{item}"
                if len(candidate) <= KAKAO_TEXT_LIMIT:
                    cur = candidate
                else:
                    messages.append(cur)
                    cur = f"{header}(계속)\n{item}"
    if cur:
        messages.append(cur)

    # 마지막 안내 메시지에 실제 주가 백테스트 웹앱 링크를 텍스트로 직접 포함하여 발송
    messages.append(f"📊 실제 주가 백테스트 차트·타점 웹앱\n아래 링크를 눌러 확인하세요:\n{dashboard_url}")
    return messages


def refresh_access_token() -> str:
    data = {
        "grant_type": "refresh_token",
        "client_id": os.environ["KAKAO_REST_API_KEY"],
        "refresh_token": os.environ["KAKAO_REFRESH_TOKEN"],
    }
    if os.environ.get("KAKAO_CLIENT_SECRET"):
        data["client_secret"] = os.environ["KAKAO_CLIENT_SECRET"]
    r = requests.post("https://kauth.kakao.com/oauth/token", data=data, timeout=10)
    if not r.ok:
        print("[토큰 갱신 실패]", r.status_code, r.text, file=sys.stderr)
    r.raise_for_status()
    body = r.json()
    if "refresh_token" in body:
        print("[알림] 새 refresh_token 발급됨:\n" + body["refresh_token"], file=sys.stderr)
    return body["access_token"]


def send_kakao(access_token: str, text: str, web_url: str) -> None:
    template = {
        "object_type": "text",
        "text": text,
        "link": {"web_url": web_url, "mobile_web_url": web_url},
        "button_title": "📊 실제 주가 백테스트 차트 보기",
    }
    r = requests.post(
        "https://kapi.kakao.com/v2/api/talk/memo/default/send",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"template_object": json.dumps(template, ensure_ascii=False)},
        timeout=10,
    )
    r.raise_for_status()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="실제 주가 지표 알림 및 웹앱 자동 생성")
    parser.add_argument("--market", choices=["all", "kr", "us", "btc"], default="all")
    args = parser.parse_args()

    all_datasets = []
    for h in HOLDINGS:
        ds = fetch_stock_dataset(*h)
        if ds:
            all_datasets.append(ds)
    btc_ds = fetch_btc_dataset()
    if btc_ds:
        all_datasets.append(btc_ds)

    if all_datasets:
        update_web_dashboard(all_datasets)

    datasets_map = {d["id"]: d for d in all_datasets}
    dashboard_url = get_dashboard_url()
    token = refresh_access_token()
    messages = build_messages(datasets_map, dashboard_url=dashboard_url, market=args.market)
    for msg in messages:
        send_kakao(token, msg, dashboard_url)
    print(f"[{args.market.upper()}] 전송 완료 (총 {len(messages)}건 / 링크: {dashboard_url})")
