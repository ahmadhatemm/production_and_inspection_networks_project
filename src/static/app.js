// Line 01 — Production & Inspection Control HMI Controller
// Binds UI controls and telemetry views to OperatorClient

document.addEventListener('DOMContentLoaded', () => {
    // Connection & Header Badges
    const inputGwHost = document.getElementById('input-gw-host');
    const inputGwPort = document.getElementById('input-gw-port');
    const btnConnect = document.getElementById('btn-connect');

    const elModeBadge = document.getElementById('mode-badge');
    const elWsBadge = document.getElementById('ws-status-badge');
    const elHeartbeatBadge = document.getElementById('heartbeat-badge');

    // Alert Banners & Report Drawer
    const elWatchdogBanner = document.getElementById('watchdog-banner');
    const elWatchdogText = document.getElementById('watchdog-text');
    const elFaultBanner = document.getElementById('fault-banner');
    const elFaultCode = document.getElementById('fault-code');
    const elFaultDevice = document.getElementById('fault-device');
    const elFaultMessage = document.getElementById('fault-message');
    const btnBannerClearFault = document.getElementById('btn-banner-clear-fault');

    const elReportPanel = document.getElementById('report-panel');
    const elReportSubtitle = document.getElementById('report-subtitle');
    const btnExportCsv = document.getElementById('btn-export-csv');
    const btnCloseReport = document.getElementById('btn-close-report');
    const btnFetchReport = document.getElementById('btn-fetch-report');

    // Milestone 2: Benchmark Results Panel Elements
    const elBenchmarkPanel = document.getElementById('benchmark-panel');
    const elBmSubtitle = document.getElementById('bm-subtitle');
    const elBmTransportBadge = document.getElementById('bm-transport-badge');
    const elBmAvgLatency = document.getElementById('bm-avg-latency');
    const elBmMaxLatency = document.getElementById('bm-max-latency');
    const elBmJitter = document.getElementById('bm-jitter');
    const elBmThroughput = document.getElementById('bm-throughput');
    const elBmRetries = document.getElementById('bm-retries');
    const elBmDeltaBar = document.getElementById('bm-delta-bar');
    const elBmCompareBody = document.getElementById('bm-compare-body');
    const elBmTableBody = document.getElementById('bm-table-body');
    const btnExportBmCsv = document.getElementById('btn-export-bm-csv');
    const btnClearBm = document.getElementById('btn-clear-bm');
    const btnCloseBm = document.getElementById('btn-close-bm');
    const btnToggleBenchPanel = document.getElementById('btn-toggle-bench-panel');

    // KPI Cards
    const elStateLed = document.getElementById('state-led');
    const elGatewayState = document.getElementById('gateway-state');
    const elStateHint = document.getElementById('state-hint');
    const elProduced = document.getElementById('count-produced');
    const elQueued = document.getElementById('count-queued');
    const elInspected = document.getElementById('count-inspected');
    const elTarget = document.getElementById('count-target');
    const elBatchBar = document.getElementById('batch-bar');

    const elAccepted = document.getElementById('count-accepted');
    const elRejected = document.getElementById('count-rejected');
    const elActiveRuleLabel = document.getElementById('active-rule-label');
    const elConfirmedTimings = document.getElementById('confirmed-timings');

    const elQueueDepth = document.getElementById('queue-depth');
    const elQueueCapLabel = document.getElementById('queue-cap-label');
    const elQueueBar = document.getElementById('queue-bar');
    const elQueueBlocked = document.getElementById('queue-blocked');

    // Field Device Nodes (Station A & Station B)
    const elEspALed = document.getElementById('esp-a-led');
    const elEspAStatus = document.getElementById('esp-a-status');
    const elEspAHb = document.getElementById('esp-a-hb');
    const elEspAHbBar = document.getElementById('esp-a-hb-bar');

    const elEspBLed = document.getElementById('esp-b-led');
    const elEspBStatus = document.getElementById('esp-b-status');
    const elEspBHb = document.getElementById('esp-b-hb');
    const elEspBHbBar = document.getElementById('esp-b-hb-bar');

    // Forms & Action Buttons
    const elValidationMsg = document.getElementById('validation-msg');
    const inputTargetParts = document.getElementById('input-target-parts');
    const inputCycleTime = document.getElementById('input-cycle-time');
    const inputInspectTime = document.getElementById('input-inspect-time');
    const inputRuleN = document.getElementById('input-rule-n');
    const inputRuleK = document.getElementById('input-rule-k');
    const elRulePreviewChips = document.getElementById('rule-preview-chips');

    const btnStart = document.getElementById('btn-start');
    const btnPause = document.getElementById('btn-pause');
    const btnResume = document.getElementById('btn-resume');
    const btnStop = document.getElementById('btn-stop');
    const btnClearFault = document.getElementById('btn-clear-fault');
    const btnSetConfig = document.getElementById('btn-set-config');
    const btnModeProd = document.getElementById('btn-mode-prod');
    const btnModeBench = document.getElementById('btn-mode-bench');

    // Tables & Console
    const tableCmdsBody = document.querySelector('#table-cmds tbody');
    const tablePartsBody = document.querySelector('#table-parts tbody');
    const logBox = document.getElementById('log-box');

    // Auto-populate Gateway IP/Port from current browser URL
    inputGwHost.value = window.location.hostname || 'localhost';
    inputGwPort.value = window.location.port ? parseInt(window.location.port, 10) : 8080;

    let client = null;
    const activeCommandRows = new Map();
    const activePartRows = new Map();
    const partHistory = [];
    const benchmarkRuns = [];

    const STATE_META = {
        idle: { hint: 'Ready for configuration or batch start', led: 'led-gray' },
        running: { hint: 'Production & inspection active', led: 'led-green' },
        paused: { hint: 'Batch paused — inspection rule editable', led: 'led-amber' },
        fault: { hint: 'System halted — clear fault to return to idle', led: 'led-red' }
    };

    function log(msg, color = '#86efac') {
        const timeStr = new Date().toISOString().substring(11, 23);
        const div = document.createElement('div');
        div.style.color = color;
        div.textContent = `[${timeStr}] ${msg}`;
        logBox.appendChild(div);
        logBox.scrollTop = logBox.scrollHeight;
    }

    function showValidationError(msg) {
        if (!msg) {
            elValidationMsg.classList.add('hidden');
            elValidationMsg.textContent = '';
            return;
        }
        elValidationMsg.textContent = msg;
        elValidationMsg.classList.remove('hidden');
    }

    // Live deterministic preview: FAIL when (part_id + K) mod N == 0
    function updateRulePreview() {
        const N = parseInt(inputRuleN.value, 10);
        const K = parseInt(inputRuleK.value, 10);
        elRulePreviewChips.innerHTML = '';

        if (isNaN(N) || N < 1 || isNaN(K) || K < 0) {
            elRulePreviewChips.innerHTML = '<span style="color:#ef4444;">Invalid N (&ge;1) or K (&ge;0)</span>';
            return;
        }

        for (let partId = 1; partId <= 8; partId++) {
            const isFail = ((partId + K) % N) === 0;
            const chip = document.createElement('span');
            chip.className = isFail ? 'chip-fail' : 'chip-pass';
            chip.textContent = `#${partId}:${isFail ? 'FAIL' : 'PASS'}`;
            elRulePreviewChips.appendChild(chip);
        }
    }

    inputRuleN.addEventListener('input', updateRulePreview);
    inputRuleK.addEventListener('input', updateRulePreview);
    updateRulePreview();

    // --- 3-Stage Command Table Updater ---
    function addOrUpdateCmdRow(cmd_id, cmdName, stage, details = '') {
        let row = activeCommandRows.get(cmd_id);
        if (!row) {
            row = document.createElement('tr');
            row.innerHTML = `
                <td class="mono"><strong>#${cmd_id}</strong></td>
                <td class="mono"><code>${cmdName}</code></td>
                <td class="col-delivered"><span class="tag-stage">SENDING</span></td>
                <td class="col-accepted">-</td>
                <td class="col-completed">-</td>
                <td class="col-details">${details}</td>
            `;
            tableCmdsBody.prepend(row);
            activeCommandRows.set(cmd_id, row);
        }

        const tdDelivered = row.querySelector('.col-delivered');
        const tdAccepted = row.querySelector('.col-accepted');
        const tdCompleted = row.querySelector('.col-completed');
        const tdDetails = row.querySelector('.col-details');

        if (stage === 'delivered') {
            tdDelivered.innerHTML = `<span class="tag-delivered">DELIVERED</span>`;
        } else if (stage === 'accepted') {
            tdDelivered.innerHTML = `<span class="tag-delivered">DELIVERED</span>`;
            tdAccepted.innerHTML = `<span class="tag-accepted">ACCEPTED</span>`;
        } else if (stage === 'completed') {
            tdDelivered.innerHTML = `<span class="tag-delivered">DELIVERED</span>`;
            tdAccepted.innerHTML = `<span class="tag-accepted">ACCEPTED</span>`;
            tdCompleted.innerHTML = `<span class="tag-completed">COMPLETED</span>`;
        } else if (stage === 'rejected') {
            tdAccepted.innerHTML = `<span class="tag-rejected">REJECTED</span>`;
        } else if (stage === 'failed') {
            tdDelivered.innerHTML = `<span class="tag-rejected">FAILED</span>`;
        }

        if (details) {
            tdDetails.textContent = details;
        }
    }

    // --- 5-Stage Part & Inspection Pipeline Updater ---
    function updatePartRow(msg) {
        let row = activePartRows.get(msg.part_id);
        if (!row) {
            row = document.createElement('tr');
            row.innerHTML = `
                <td class="mono"><strong>#${msg.part_id}</strong></td>
                <td class="col-job mono">-</td>
                <td class="col-stage">-</td>
                <td class="col-verdict"><span style="color:var(--text-muted);">PENDING</span></td>
                <td class="col-ts mono">-</td>
            `;
            tablePartsBody.prepend(row);
            activePartRows.set(msg.part_id, row);

            if (tablePartsBody.children.length > 100) {
                tablePartsBody.removeChild(tablePartsBody.lastChild);
            }
        }

        if (msg.job_id !== undefined && msg.job_id !== null) {
            row.querySelector('.col-job').textContent = `#${msg.job_id}`;
        }

        const stageClass = msg.stage === 'completed' ? 'tag-completed' : 'tag-stage';
        row.querySelector('.col-stage').innerHTML = `<span class="${stageClass}">${msg.stage}</span>`;

        if (msg.stage === 'completed' && msg.verdict) {
            const isPass = msg.verdict === 'PASS';
            row.querySelector('.col-verdict').innerHTML = `<span class="${isPass ? 'verdict-pass' : 'verdict-fail'}">${msg.verdict}</span>`;
            partHistory.push({
                part_id: msg.part_id,
                job_id: msg.job_id,
                verdict: msg.verdict,
                ts: msg.ts
            });
        }

        row.querySelector('.col-ts').textContent = new Date(msg.ts || Date.now()).toLocaleTimeString();
    }

    // --- Device Connectivity & Heartbeat Age Updater ---
    function updateDeviceCard(dev, elLed, elStatus, elHb, elBar) {
        if (!dev) return;
        const connected = Boolean(dev.connected);
        const ageMs = dev.heartbeat_age_ms !== undefined ? dev.heartbeat_age_ms : 0;

        elLed.className = `led-indicator ${connected ? 'led-green' : 'led-red'}`;
        elStatus.textContent = connected ? 'CONNECTED' : 'DISCONNECTED';
        elStatus.className = `node-badge ${connected ? 'badge-online' : 'badge-offline'}`;
        elHb.textContent = `${ageMs} ms`;

        const pct = Math.min(100, (ageMs / 3000) * 100);
        elBar.style.width = `${pct}%`;
        if (!connected || ageMs >= 2500) {
            elBar.style.background = '#ef4444';
        } else if (ageMs >= 1500) {
            elBar.style.background = '#f59e0b';
        } else {
            elBar.style.background = '#22c55e';
        }
    }

    // --- Batch Completion Summary Drawer ---
    function renderBatchReport(report, sourceLabel = 'Live Batch Completion Event') {
        if (!report) return;
        const target = report.target || 0;
        const inspected = report.inspected || 0;
        const accepted = report.accepted || 0;
        const rejected = report.rejected || 0;
        const yieldPct = inspected > 0 ? ((accepted / inspected) * 100).toFixed(1) : '0.0';

        document.getElementById('rep-target').textContent = target;
        document.getElementById('rep-produced').textContent = report.produced || 0;
        document.getElementById('rep-inspected').textContent = inspected;
        document.getElementById('rep-accepted').textContent = accepted;
        document.getElementById('rep-rejected').textContent = rejected;
        document.getElementById('rep-yield').textContent = `${yieldPct}%`;
        document.getElementById('rep-duration').textContent = report.duration_ms !== undefined ? `${report.duration_ms} ms` : 'N/A';

        elReportSubtitle.textContent = `${sourceLabel} • ${new Date(report.ts || Date.now()).toLocaleTimeString()}`;
        elReportPanel.classList.remove('hidden');
    }

    // --- Milestone 2: Benchmark Results Panel Helpers ---
    function getTransportTagClass(transport) {
        const t = String(transport || '').toUpperCase();
        if (t.includes('MQTT')) return 'transport-mqtt';
        if (t.includes('HTTP') || t.includes('WS')) return 'transport-http';
        return 'transport-other';
    }

    function createCell(text, className = '') {
        const td = document.createElement('td');
        if (className) td.className = className;
        td.textContent = text;
        return td;
    }

    function createTransportCell(transport) {
        const td = document.createElement('td');
        const span = document.createElement('span');
        span.className = `transport-tag ${getTransportTagClass(transport)}`;
        span.textContent = transport;
        td.appendChild(span);
        return td;
    }

    function renderBenchmarkComparison() {
        if (!elBmCompareBody) return;
        elBmCompareBody.innerHTML = '';

        if (benchmarkRuns.length === 0) {
            elBmCompareBody.innerHTML = '<tr class="bm-empty-row"><td colspan="7">Waiting for benchmark runs...</td></tr>';
            if (elBmDeltaBar) elBmDeltaBar.classList.add('hidden');
            return;
        }

        const groups = new Map();
        for (const run of benchmarkRuns) {
            if (!groups.has(run.transport)) {
                groups.set(run.transport, []);
            }
            groups.get(run.transport).push(run);
        }

        const summaryByTransport = new Map();
        for (const [transport, runs] of groups.entries()) {
            const count = runs.length;
            const meanAvg = runs.reduce((acc, r) => acc + r.avg_latency_ms, 0) / count;
            const meanMax = runs.reduce((acc, r) => acc + r.max_latency_ms, 0) / count;
            const meanJitter = runs.reduce((acc, r) => acc + r.jitter_ms, 0) / count;
            const meanThroughput = runs.reduce((acc, r) => acc + r.throughput_pps, 0) / count;
            const totalRetries = runs.reduce((acc, r) => acc + r.retries, 0);
            const totalDropped = runs.reduce((acc, r) => acc + r.dropped, 0);

            summaryByTransport.set(transport, {
                count,
                meanAvg,
                meanMax,
                meanJitter,
                meanThroughput,
                totalRetries,
                totalDropped
            });

            const tr = document.createElement('tr');
            tr.appendChild(createTransportCell(transport));
            tr.appendChild(createCell(String(count), 'mono'));
            tr.appendChild(createCell(meanAvg.toFixed(2), 'mono'));
            tr.appendChild(createCell(meanMax.toFixed(2), 'mono'));
            tr.appendChild(createCell(meanJitter.toFixed(2), 'mono'));
            tr.appendChild(createCell(meanThroughput.toFixed(2), 'mono'));
            tr.appendChild(createCell(`${totalRetries} / ${totalDropped}`, 'mono'));
            elBmCompareBody.appendChild(tr);
        }

        // Display quick HTTP/WS vs. MQTT comparison summary when both transports are present
        if (elBmDeltaBar) {
            const transports = Array.from(summaryByTransport.keys());
            const httpKey = transports.find(t => t.includes('HTTP') || t.includes('WS'));
            const mqttKey = transports.find(t => t.includes('MQTT'));
            if (httpKey && mqttKey) {
                const h = summaryByTransport.get(httpKey);
                const m = summaryByTransport.get(mqttKey);
                const latDiff = h.meanAvg - m.meanAvg;
                const latWinner = latDiff > 0 ? mqttKey : httpKey;
                const tputWinner = m.meanThroughput >= h.meanThroughput ? mqttKey : httpKey;
                elBmDeltaBar.textContent =
                    `Comparison (${httpKey} vs ${mqttKey}): Lower mean latency → ${latWinner} ` +
                    `(${Math.abs(latDiff).toFixed(2)} ms diff) • Higher throughput → ${tputWinner} ` +
                    `(${Math.max(h.meanThroughput, m.meanThroughput).toFixed(2)} vs ${Math.min(h.meanThroughput, m.meanThroughput).toFixed(2)} pps)`;
                elBmDeltaBar.classList.remove('hidden');
            } else {
                elBmDeltaBar.classList.add('hidden');
            }
        }
    }

    function handleBenchmarkResult(msg) {
        if (!elBenchmarkPanel || !msg) return;
        elBenchmarkPanel.classList.remove('hidden');

        const run = {
            run: benchmarkRuns.length + 1,
            transport: String(msg.transport || 'UNKNOWN').toUpperCase(),
            target_parts: Number(msg.count ?? 0),
            condition: `${msg.payload_bytes} B @ ${msg.requested_rate}/s (${msg.fault})`,
            avg_latency_ms: Number(msg.avg_latency_ms ?? 0),
            max_latency_ms: Number(msg.max_latency_ms ?? msg.p95_latency_ms ?? 0),
            jitter_ms: Number(msg.jitter_ms ?? 0),
            throughput_pps: Number(msg.throughput_pps ?? 0),
            retries: Number(msg.retries ?? 0),
            dropped: Number(msg.dropped ?? 0),
            ts: msg.ts || Date.now()
        };

        benchmarkRuns.push(run);

        if (elBmTransportBadge) elBmTransportBadge.textContent = `TRANSPORT: ${run.transport}`;
        if (elBmAvgLatency) elBmAvgLatency.textContent = `${run.avg_latency_ms.toFixed(2)} ms`;
        if (elBmMaxLatency) elBmMaxLatency.textContent = `${run.max_latency_ms.toFixed(2)} ms`;
        if (elBmJitter) elBmJitter.textContent = `${run.jitter_ms.toFixed(2)} ms`;
        if (elBmThroughput) elBmThroughput.textContent = `${run.throughput_pps.toFixed(2)} pps`;
        if (elBmRetries) elBmRetries.textContent = `${run.retries} / ${run.dropped}`;
        if (elBmSubtitle) {
            elBmSubtitle.textContent = `${benchmarkRuns.length} run${benchmarkRuns.length === 1 ? '' : 's'} recorded • Last update ${new Date(run.ts).toLocaleTimeString()}`;
        }

        if (elBmTableBody) {
            const emptyRow = elBmTableBody.querySelector('.bm-empty-row');
            if (emptyRow) emptyRow.remove();

            const tr = document.createElement('tr');
            tr.appendChild(createCell(`#${run.run}`, 'mono'));
            tr.appendChild(createTransportCell(run.transport));
            tr.appendChild(createCell(String(run.target_parts), 'mono'));
            tr.appendChild(createCell(run.condition, 'mono'));
            tr.appendChild(createCell(run.avg_latency_ms.toFixed(2), 'mono'));
            tr.appendChild(createCell(run.max_latency_ms.toFixed(2), 'mono'));
            tr.appendChild(createCell(run.jitter_ms.toFixed(2), 'mono'));
            tr.appendChild(createCell(run.throughput_pps.toFixed(2), 'mono'));
            tr.appendChild(createCell(`${run.retries} / ${run.dropped}`, 'mono'));
            elBmTableBody.appendChild(tr);
        }

        renderBenchmarkComparison();
        if (btnExportBmCsv) btnExportBmCsv.disabled = false;

        log(
            `[BENCHMARK #${run.run}] ${run.transport} | avg=${run.avg_latency_ms.toFixed(2)}ms ` +
            `max=${run.max_latency_ms.toFixed(2)}ms jitter=${run.jitter_ms.toFixed(2)}ms ` +
            `tput=${run.throughput_pps.toFixed(2)}pps retries=${run.retries} dropped=${run.dropped}`,
            '#38bdf8'
        );
    }

    // --- Initialize & Bind OperatorClient ---
    function initClient() {
        if (client) {
            client.disconnect();
        }

        const host = inputGwHost.value.trim() || 'localhost';
        const port = parseInt(inputGwPort.value, 10) || 8080;

        client = new OperatorClient({
            host,
            port,
            timeoutMs: 500,
            maxRetries: 3,
            heartbeatTimeoutMs: 3000,
            transport: document.getElementById('input-link').value,
            mqtt: { username: 'operator', password: document.getElementById('input-mqtt-password').value }
        });

        // 3-Stage Command Events
        client.on('cmd_created', ({ cmd_id, cmd }) => {
            addOrUpdateCmdRow(cmd_id, cmd, 'pending', 'Transmitting HTTP POST...');
        });

        client.on('cmd_delivered', ({ cmd_id, cmd, status, attempt }) => {
            addOrUpdateCmdRow(cmd_id, cmd, 'delivered', `HTTP ${status} (attempt ${attempt})`);
            log(`[1-DELIVERED] cmd_id=${cmd_id} (${cmd}) HTTP ${status}`, '#38bdf8');
        });

        client.on('cmd_accepted', ({ cmd_id, cmd, duplicate }) => {
            const dupTag = duplicate ? ' [DUPLICATE SUPPRESSED]' : '';
            addOrUpdateCmdRow(cmd_id, cmd, 'accepted', `Gateway validated${dupTag}`);
            log(`[2-ACCEPTED] cmd_id=${cmd_id} (${cmd})${dupTag}`, '#22c55e');
        });

        client.on('cmd_completed', ({ cmd_id, cmd }) => {
            addOrUpdateCmdRow(cmd_id, cmd, 'completed', 'Confirmed downstream');
            log(`[3-COMPLETED] cmd_id=${cmd_id} (${cmd}) completed via WS`, '#d8b4fe');
        });

        client.on('cmd_rejected', ({ cmd_id, cmd, error }) => {
            addOrUpdateCmdRow(cmd_id, cmd, 'rejected', `${error.code}: ${error.message}`);
            log(`[REJECTED] cmd_id=${cmd_id} (${cmd}) -> ${error.code}: ${error.message}`, '#ef4444');
        });

        client.on('cmd_retry', ({ cmd_id, cmd, attempt, nextAttempt }) => {
            addOrUpdateCmdRow(cmd_id, cmd, 'pending', `Timeout — retrying (${nextAttempt}/${client.maxRetries + 1})...`);
            log(`[RETRY] cmd_id=${cmd_id} (${cmd}) attempt ${attempt} timed out -> try ${nextAttempt}`, '#f59e0b');
        });

        client.on('cmd_failed', ({ cmd_id, cmd, error, reason }) => {
            const errMsg = error ? error.message : (reason || 'Command failed');
            addOrUpdateCmdRow(cmd_id, cmd, 'failed', errMsg);
            log(`[FAILED] cmd_id=${cmd_id} (${cmd}) -> ${errMsg}`, '#ef4444');
        });

        // WebSocket & Watchdog Events
        client.on('ws_connected', async () => {
            const link = client.getTransport() === 'mqtt' ? 'MQTT' : 'WS';
            elWsBadge.textContent = `${link}: CONNECTED`;
            elWsBadge.className = 'status-pill pill-ok';
            elWatchdogBanner.classList.add('hidden');
            log(`${link} connected`, '#22c55e');

            try {
                await client.getStatus();
            } catch (_) { /* Initial WS status frame handles hydration */ }
        });

        client.on('ws_disconnected', () => {
            elWsBadge.textContent = 'DISCONNECTED';
            elWsBadge.className = 'status-pill pill-err';
            log('Disconnected from the gateway — reconnecting...', '#ef4444');
        });

        client.on('heartbeat_timeout', ({ timeSinceLastMs }) => {
            elHeartbeatBadge.textContent = `TELEMETRY STALE (${timeSinceLastMs} ms)`;
            elHeartbeatBadge.className = 'status-pill pill-err';
            elWatchdogText.textContent = `No telemetry received from Gateway for ${timeSinceLastMs} ms (> 3000 ms limit).`;
            elWatchdogBanner.classList.remove('hidden');
            log(`[WATCHDOG] Telemetry stale (${timeSinceLastMs} ms > 3000 ms)`, '#f59e0b');
        });

        // Live Telemetry Stream
        client.on('status', (status) => {
            elHeartbeatBadge.textContent = 'TELEMETRY: ACTIVE';
            elHeartbeatBadge.className = 'status-pill pill-ok';
            elWatchdogBanner.classList.add('hidden');

            const state = status.state || 'idle';
            const mode = status.mode || 'production';
            const meta = STATE_META[state] || STATE_META.idle;

            elGatewayState.textContent = state.toUpperCase();
            elGatewayState.className = `state-badge state-${state}`;
            elStateLed.className = `led-indicator ${meta.led}`;
            elStateHint.textContent = meta.hint;

            elModeBadge.textContent = `MODE: ${mode.toUpperCase()}`;
            btnModeProd.classList.toggle('mode-active', mode === 'production');
            btnModeBench.classList.toggle('mode-active', mode === 'benchmark');

            if (mode === 'benchmark' && elBenchmarkPanel) {
                elBenchmarkPanel.classList.remove('hidden');
            }
            if (status.transport && elBmTransportBadge) {
                elBmTransportBadge.textContent = `TRANSPORT: ${String(status.transport).toUpperCase()}`;
            }

            if (state !== 'fault') {
                elFaultBanner.classList.add('hidden');
            }

            if (status.batch) {
                const { target, produced, queued, inspected, accepted, rejected } = status.batch;
                elProduced.textContent = produced;
                elQueued.textContent = queued;
                elInspected.textContent = inspected;
                elTarget.textContent = `/ ${target} INSPECTED`;
                elAccepted.textContent = accepted;
                elRejected.textContent = rejected;

                const batchPct = target > 0 ? Math.min(100, (inspected / target) * 100) : 0;
                elBatchBar.style.width = `${batchPct}%`;
            }

            if (status.queue) {
                const { depth, capacity, blocked } = status.queue;
                elQueueDepth.textContent = `${depth} / ${capacity}`;
                elQueueCapLabel.textContent = `Cap: ${capacity}`;
                const qPct = capacity > 0 ? Math.min(100, (depth / capacity) * 100) : 0;
                elQueueBar.style.width = `${qPct}%`;

                if (blocked) {
                    elQueueBlocked.style.display = 'inline-block';
                    elQueueBar.style.background = '#ef4444';
                } else {
                    elQueueBlocked.style.display = 'none';
                    elQueueBar.style.background = '#38bdf8';
                }
            }

            if (status.params) {
                const { cycle_time_ms, inspect_time_ms, N, K } = status.params;
                elConfirmedTimings.textContent = `Cycle: ${cycle_time_ms} ms | Inspect: ${inspect_time_ms} ms`;
                elActiveRuleLabel.textContent = N === null ? 'not set yet' : `(part_id + ${K}) mod ${N} == 0`;
            }

            if (status.devices) {
                updateDeviceCard(status.devices.esp32_a, elEspALed, elEspAStatus, elEspAHb, elEspAHbBar);
                updateDeviceCard(status.devices.esp32_b, elEspBLed, elEspBStatus, elEspBHb, elEspBHbBar);
            }

            // State-Machine Button Interlocks
            btnStart.disabled = (state !== 'idle');
            btnPause.disabled = (state !== 'running');
            btnResume.disabled = (state !== 'paused');
            btnStop.disabled = (state !== 'running' && state !== 'paused');
            btnClearFault.disabled = (state !== 'fault');
            btnSetConfig.disabled = (state !== 'idle' && state !== 'paused');
            btnModeProd.disabled = (state !== 'idle');
            btnModeBench.disabled = (state !== 'idle');
        });

        client.on('part_event', (msg) => {
            updatePartRow(msg);
        });

        client.on('batch_complete', (summary) => {
            log(`=== BATCH COMPLETE === Target: ${summary.target}, Accepted: ${summary.accepted}, Rejected: ${summary.rejected}, Duration: ${summary.duration_ms} ms`, '#d8b4fe');
            renderBatchReport(summary, 'Live Batch Completion Event');
        });

        client.on('fault', (fault) => {
            elFaultCode.textContent = fault.code || 'FAULT';
            elFaultDevice.textContent = fault.device || 'gateway';
            elFaultMessage.textContent = fault.message || 'Fault condition triggered';
            elFaultBanner.classList.remove('hidden');
            log(`[SYSTEM FAULT] ${fault.code} (${fault.device}): ${fault.message}`, '#ef4444');
        });

        // Milestone 2: Benchmark Result Events (direct + fallback for unupdated client)
        client.on('benchmark_result', (msg) => {
            handleBenchmarkResult(msg);
        });

        client.on('unknown_message', (msg) => {
            if (msg && msg.type === 'benchmark_result') {
                handleBenchmarkResult(msg);
            }
        });

        client.connect();
    }

    // --- Operator Command Button Handlers ---
    btnConnect.addEventListener('click', () => initClient());
    document.getElementById('input-link').addEventListener('change', () => initClient());
    document.getElementById('input-mqtt-password').addEventListener('change', () => {
        if (document.getElementById('input-link').value === 'mqtt') initClient();
    });

    // Start and stop a benchmark. The results come back as benchmark_result events.
    document.getElementById('btn-bm-start').addEventListener('click', () => {
        client.sendCommand('/api/v1/benchmark/start', 'benchmark/start', {
            transport: document.getElementById('input-bm-transport').value,
            fault: document.getElementById('input-bm-fault').value,
            count: parseInt(document.getElementById('input-bm-count').value, 10),
            repetitions: parseInt(document.getElementById('input-bm-repetitions').value, 10)
        });
    });
    document.getElementById('btn-bm-stop').addEventListener('click', () => {
        client.sendCommand('/api/v1/benchmark/stop', 'benchmark/stop');
    });

    btnStart.addEventListener('click', async () => {
        showValidationError('');
        const target_parts = parseInt(inputTargetParts.value, 10);
        const cycle_time_ms = parseInt(inputCycleTime.value, 10);
        const inspect_time_ms = parseInt(inputInspectTime.value, 10);

        if (isNaN(target_parts) || target_parts < 1 || target_parts > 10000) {
            showValidationError('target_parts must be between 1 and 10,000.');
            return;
        }
        if (isNaN(cycle_time_ms) || cycle_time_ms < 10 || cycle_time_ms > 60000) {
            showValidationError('cycle_time_ms must be between 10 and 60,000 ms.');
            return;
        }
        if (isNaN(inspect_time_ms) || inspect_time_ms < 10 || inspect_time_ms > 60000) {
            showValidationError('inspect_time_ms must be between 10 and 60,000 ms.');
            return;
        }

        elReportPanel.classList.add('hidden');
        await client.startBatch({ target_parts, cycle_time_ms, inspect_time_ms });
    });

    btnPause.addEventListener('click', async () => {
        await client.pauseBatch();
    });

    btnResume.addEventListener('click', async () => {
        await client.resumeBatch();
    });

    btnStop.addEventListener('click', async () => {
        await client.stopBatch();
    });

    btnClearFault.addEventListener('click', async () => {
        await client.clearFault();
    });

    btnBannerClearFault.addEventListener('click', async () => {
        await client.clearFault();
    });

    btnSetConfig.addEventListener('click', async () => {
        showValidationError('');
        const N = parseInt(inputRuleN.value, 10);
        const K = parseInt(inputRuleK.value, 10);

        if (isNaN(N) || N < 1) {
            showValidationError('Modulus N must be an integer >= 1.');
            return;
        }
        if (isNaN(K) || K < 0) {
            showValidationError('Offset K must be an integer >= 0.');
            return;
        }

        await client.setInspectionConfig({ N, K });
    });

    btnModeProd.addEventListener('click', async () => {
        await client.setMode({ mode: 'production' });
    });

    btnModeBench.addEventListener('click', async () => {
        await client.setMode({ mode: 'benchmark' });
    });

    btnFetchReport.addEventListener('click', async () => {
        try {
            const report = await client.getBatchReport();
            renderBatchReport(report, 'Fetched via GET /api/v1/batch/report');
            if (report && report.benchmark) {
                handleBenchmarkResult(report.benchmark);
            } else if (report && report.avg_latency_ms !== undefined) {
                handleBenchmarkResult(report);
            }
        } catch (err) {
            log(`Failed to fetch batch report: ${err.message}`, '#ef4444');
        }
    });

    if (btnToggleBenchPanel) {
        btnToggleBenchPanel.addEventListener('click', () => {
            if (elBenchmarkPanel) {
                elBenchmarkPanel.classList.toggle('hidden');
            }
        });
    }

    if (btnCloseBm) {
        btnCloseBm.addEventListener('click', () => {
            if (elBenchmarkPanel) {
                elBenchmarkPanel.classList.add('hidden');
            }
        });
    }

    if (btnClearBm) {
        btnClearBm.addEventListener('click', () => {
            benchmarkRuns.length = 0;
            if (elBmTableBody) {
                elBmTableBody.innerHTML = '<tr class="bm-empty-row"><td colspan="9">No benchmark runs recorded yet.</td></tr>';
            }
            if (elBmAvgLatency) elBmAvgLatency.textContent = '-- ms';
            if (elBmMaxLatency) elBmMaxLatency.textContent = '-- ms';
            if (elBmJitter) elBmJitter.textContent = '-- ms';
            if (elBmThroughput) elBmThroughput.textContent = '-- pps';
            if (elBmRetries) elBmRetries.textContent = '0 / 0';
            if (elBmSubtitle) elBmSubtitle.textContent = 'Transport performance & HTTP/WS vs. MQTT comparison';
            if (btnExportBmCsv) btnExportBmCsv.disabled = true;
            renderBenchmarkComparison();
        });
    }

    if (btnExportBmCsv) {
        btnExportBmCsv.addEventListener('click', () => {
            if (benchmarkRuns.length === 0) return;
            const headers = [
                'run',
                'transport',
                'target_parts',
                'condition',
                'avg_latency_ms',
                'max_latency_ms',
                'jitter_ms',
                'throughput_pps',
                'retries',
                'dropped',
                'timestamp_iso'
            ];
            const rows = benchmarkRuns.map(r => [
                r.run,
                `"${String(r.transport).replace(/"/g, '""')}"`,
                r.target_parts,
                `"${r.condition}"`,
                r.avg_latency_ms.toFixed(2),
                r.max_latency_ms.toFixed(2),
                r.jitter_ms.toFixed(2),
                r.throughput_pps.toFixed(2),
                r.retries,
                r.dropped,
                new Date(r.ts).toISOString()
            ].join(','));
            const blob = new Blob([[headers.join(','), ...rows].join('\n')], { type: 'text/csv;charset=utf-8;' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `mct431_benchmark_${Date.now()}.csv`;
            a.click();
            URL.revokeObjectURL(url);
        });
    }

    btnCloseReport.addEventListener('click', () => {
        elReportPanel.classList.add('hidden');
    });

    btnExportCsv.addEventListener('click', () => {
        if (partHistory.length === 0) {
            log('No completed part verdicts in current session to export.', '#f59e0b');
            return;
        }
        const header = 'part_id,job_id,verdict,timestamp_iso\n';
        const rows = partHistory.map(p => `${p.part_id},${p.job_id},${p.verdict},${new Date(p.ts).toISOString()}`).join('\n');
        const blob = new Blob([header + rows], { type: 'text/csv' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `line01_batch_verdicts_${Date.now()}.csv`;
        a.click();
        URL.revokeObjectURL(url);
    });

    document.getElementById('btn-clear-cmds').addEventListener('click', () => {
        tableCmdsBody.innerHTML = '';
        activeCommandRows.clear();
    });

    document.getElementById('btn-clear-parts').addEventListener('click', () => {
        tablePartsBody.innerHTML = '';
        activePartRows.clear();
        partHistory.length = 0;
    });

    document.getElementById('btn-clear-log').addEventListener('click', () => {
        logBox.innerHTML = '';
    });

    // Boot initial connection
    initClient();
});