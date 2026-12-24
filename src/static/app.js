/* The dashboard. It only shows what the gateway reports, and never decides PASS or FAIL itself.
 *
 * operator_client.js does the talking (HTTP + WebSocket, or MQTT) and calls us with events:
 *   status          once a second: state, mode, counts, queue, both boards   -> showStatus()
 *   part_event      one part moved on: queued, ... completed (PASS or FAIL)  -> onPart()
 *   cmd_...         a command was delivered, accepted, completed, ...        -> setCommand()
 *   benchmark_result, batch_complete, fault
 */
const $ = (id) => document.getElementById(id);

let client = null;
let online = false;
let status = null;                  // the last status message
let faultText = '';
let report = null;                  // the last finished batch
let benchRunning = false;
let parts = new Map();              // part_id -> {id, madeAt, waited, verdict, el}
const partLog = [];                 // every finished part, for the CSV file
const commands = new Map();         // cmd_id -> its table row
const runs = [];                    // benchmark runs of this session

/* ------------------------------ production page ------------------------------ */

const STATES = { idle: 'Idle', running: 'Running', paused: 'Paused', fault: 'Fault' };

function showStatus(s) {
    const before = status;
    status = s;
    const b = s.batch;
    if (before && (b.produced < before.batch.produced || (s.state === 'running' && before.state === 'idle'))) {
        clearParts(b.produced);
    }
    if (s.state === 'running') report = null;
    if (s.mode === 'production') benchRunning = false;

    // Opened in the middle of a batch: these parts are waiting, but we did not see when they were made
    for (let id = b.inspected + 1; id <= b.inspected + s.queue.depth; id++) {
        if (!parts.has(id)) parts.set(id, { id, madeAt: null });
    }
    if (!before && s.params.N) {                    // show the rule and the times that are really in use
        $('in-n').value = s.params.N;
        $('in-k').value = s.params.K;
        if (b.target) {
            $('in-cycle').value = s.params.cycle_time_ms;
            $('in-inspect').value = s.params.inspect_time_ms;
        }
    }
    draw();
}

function clearParts(keepUpTo = 0) {
    for (const [id, p] of parts) {
        if (id > keepUpTo || p.verdict) {
            if (p.el) p.el.remove();
            parts.delete(id);
        }
    }
}

function onPart(msg) {
    let p = parts.get(msg.part_id);
    if (msg.stage === 'produced' && msg.part_id === 1 || p && p.verdict && msg.stage !== 'completed') {
        clearParts();                               // part numbers start again: a new batch
        p = null;
    }
    if (msg.stage === 'produced') parts.set(msg.part_id, { id: msg.part_id, madeAt: msg.ts });
    if (msg.stage === 'queued' && p) p.queued = true;
    if (msg.stage === 'completed') {
        if (!p) parts.set(msg.part_id, p = { id: msg.part_id, madeAt: null });
        p.verdict = msg.verdict;
        p.waited = p.madeAt ? msg.ts - p.madeAt : null;
        partLog.push([msg.part_id, msg.job_id, msg.verdict, p.waited === null ? '' : p.waited, new Date(msg.ts).toISOString()]);
        const el = p.el;
        setTimeout(() => el && el.remove(), 1100);  // it has left the belt
    }
    draw();
}

function draw() {
    if (!status) return;
    const s = status, b = s.batch, q = s.queue, a = s.devices.esp32_a, bb = s.devices.esp32_b;
    const benchMode = s.mode === 'benchmark';
    const state = online ? s.state : 'offline';
    document.body.dataset.state = state;

    /* the title and the buttons */
    let title = STATES[s.state], detail = `${b.inspected} of ${b.target} parts inspected`;
    if (!online) {
        title = 'No connection';
        detail = 'The gateway is not answering. What you see below may be old.';
    } else if (s.state === 'fault') {
        detail = faultText || 'Something stopped the batch. The log says what.';
    } else if (benchRunning) {
        title = 'Benchmarking';
        detail = 'ESP32 A comes back when the benchmark has finished.';
    } else if (s.state === 'idle' && report) {
        title = 'Batch complete';
        detail = `${report.accepted} accepted and ${report.rejected} rejected in ${(report.duration_ms / 1000).toFixed(1)} s`;
    } else if (s.state === 'idle') {
        detail = a.connected && bb.connected ? 'Ready for a batch' : 'Waiting for both boards';
    }
    $('headline').textContent = title;
    $('detail').textContent = detail;
    $('btn-main').textContent = { idle: 'Start', running: 'Pause', paused: 'Resume', fault: 'Clear fault' }[s.state];
    $('btn-main').disabled = !online || benchRunning || (s.state === 'idle' && !(a.connected && bb.connected));
    $('btn-stop').disabled = !online || (s.state !== 'running' && s.state !== 'paused');
    $('btn-rule').disabled = !online || (s.state !== 'idle' && s.state !== 'paused');

    /* the two stations */
    const inUse = benchRunning || (benchMode && !a.connected);
    $('station-a').classList.toggle('off', !a.connected);
    $('a-note').textContent = inUse ? 'In use by the benchmark'
        : !a.connected ? 'Not connected'
        : q.blocked ? 'Waiting for a free place'
        : s.state === 'running' ? (b.produced >= b.target ? 'All parts made' : `Making part ${b.produced + 1}`)
        : s.state === 'paused' ? 'Paused' : 'Connected by USB';
    const inspecting = q.depth > 0 && bb.connected;
    $('beam').classList.toggle('on', inspecting);
    $('b-note').lastElementChild.textContent = !bb.connected ? 'is not connected'
        : benchRunning ? 'is answering the benchmark'
        : inspecting ? `checks part ${b.inspected + 1}` : 'has nothing to check';
    $('queue-note').textContent = q.blocked ? `Production waits for a free place, ${q.depth} of ${q.capacity} used`
        : q.depth ? `${q.depth} of ${q.capacity} places in the queue used` : 'The queue is empty';
    for (const key of ['accepted', 'rejected']) {
        $(key).firstElementChild.textContent = b[key];
        $(key).classList.toggle('long', b[key] > 999);
    }
    drawParts(q);
    drawBars();
    showDevices();
    drawBenchmarkStatus();
}

/* Places every box: waiting parts stand in a row behind the arch, finished ones roll on or fall into the chute. */
function drawParts(q) {
    const step = Math.min(8.4, 42 / Math.max(1, q.capacity));
    const waiting = [...parts.values()].filter((p) => !p.verdict).sort((x, y) => x.id - y.id);
    waiting.forEach((p, place) => {
        if (place >= q.capacity) return;            // finished, but still inside ESP32 A
        if (!p.el) {
            p.el = document.createElement('div');
            p.el.className = 'part' + (p.id > 999 ? ' wide' : '');
            p.el.innerHTML = '<i class="lid"></i><i class="side"></i><i class="face"></i>';
            p.el.lastElementChild.textContent = p.id;
            p.el.style.left = '9%';
            $('parts').append(p.el);
            p.el.getBoundingClientRect();           // so the browser animates from ESP32 A
        }
        p.el.style.left = `${62.5 - place * step}%`;
    });
    for (const p of parts.values()) {
        if (!p.verdict || !p.el) continue;
        const bad = p.verdict === 'FAIL';
        p.el.classList.toggle('bad', bad);
        p.el.style.left = bad ? '73.4%' : '82%';
        if (bad) p.el.style.top = '212px';
        setTimeout(() => { p.el.style.opacity = 0; }, 650);
    }
}

/* One bar for each part, at most the last 40. A hatched bar is still growing: that part is waiting. */
function drawBars() {
    const target = status.batch.target;
    const last = Math.min(target, Math.max(40, status.batch.produced + 1));
    const list = [];
    for (let id = Math.max(1, last - 39); id <= last; id++) {
        const p = parts.get(id);
        let ms = 0, kind = '', words = 'not made yet';
        if (p && p.verdict) {
            ms = p.waited || 0;
            kind = p.verdict === 'PASS' ? 'good' : 'bad';
            words = p.verdict === 'PASS' ? 'accepted' : 'rejected';
        } else if (p) {
            ms = p.madeAt ? Math.max(0, status.ts + (Date.now() - statusAt) - p.madeAt) : 0;
            kind = 'waiting';
            words = 'waiting';
        } else if (id <= status.batch.inspected) {
            kind = 'unknown';
            words = 'inspected before this page was opened';
        }
        list.push({ id, ms, kind, words });
    }
    const longest = Math.max(0, ...list.map((x) => x.ms));
    $('longest').textContent = longest ? `longest ${(longest / 1000).toFixed(1)} s` : '';
    $('bars').innerHTML = list.map((x) =>
        `<div class="bar ${x.kind}" role="img" aria-label="Part ${x.id} ${x.words}" title="Part ${x.id}: ${x.words}${x.ms ? `, ${(x.ms / 1000).toFixed(2)} s` : ''}">` +
        `<i style="height:${longest ? Math.round(x.ms / Math.max(longest, 500) * 140) : 0}px"></i>${list.length <= 20 || x.id % 5 === 0 ? x.id : '&nbsp;'}</div>`).join('');
}
let statusAt = Date.now();
setInterval(() => {                                 // let the hatched bars grow between two messages
    if (online && status && status.queue.depth && status.state === 'running') drawBars();
}, 200);

/* ------------------------------ sending commands ------------------------------ */

/* Resolves when the command has completed. Gives false if it was rejected or failed. */
function send(name, body = {}) {
    return client.sendCommand('/api/v1/' + name, name, body)
        .then((record) => record.promises.completed).then(() => true, () => false);
}

const number = (id) => Number($(id).value);

function checkForm(onlyRule) {
    const whole = (id, low, high) => Number.isInteger(number(id)) && $(id).value !== '' && number(id) >= low && number(id) <= high;
    if (!whole('in-n', 1, 4294967295)) return 'N must be a whole number, 1 or more.';
    if (!whole('in-k', 0, 4294967295)) return 'K must be a whole number, 0 or more.';
    if (onlyRule) return '';
    if (!whole('in-parts', 1, 10000)) return 'The number of parts must be between 1 and 10,000.';
    if (!whole('in-cycle', 10, 60000)) return 'The cycle time must be between 10 and 60,000 ms.';
    if (!whole('in-inspect', 10, 60000)) return 'The inspection time must be between 10 and 60,000 ms.';
    return '';
}

async function sendRule() {
    return send('config/inspection', { N: number('in-n'), K: number('in-k') });
}

async function startBatch() {
    const problem = checkForm(false);
    $('form-error').textContent = problem;
    if (problem) return;
    if (status.mode === 'benchmark' && !await send('mode', { mode: 'production' })) return;
    const rule = status.params;
    if ((rule.N !== number('in-n') || rule.K !== number('in-k')) && !await sendRule()) return;
    report = null;
    await send('batch/start', { target_parts: number('in-parts'), cycle_time_ms: number('in-cycle'), inspect_time_ms: number('in-inspect') });
}

$('btn-main').addEventListener('click', () => {
    if (status.state === 'idle') startBatch();
    else send({ running: 'batch/pause', paused: 'batch/resume', fault: 'fault/clear' }[status.state]);
});
$('btn-stop').addEventListener('click', () => send('batch/stop'));
$('btn-rule').addEventListener('click', () => {
    const problem = checkForm(true);
    $('form-error').textContent = problem;
    if (!problem) sendRule();
});
$('batch-form').addEventListener('submit', (e) => {
    e.preventDefault();
    if (status && online && status.state === 'idle') startBatch();
});

/* The three stages stay separate: delivered (it arrived), accepted (it is valid), completed (it is done). */
function setCommand(id, name, stage, note = '') {
    let row = commands.get(id);
    if (!row) {
        row = $('commands').insertRow(0);
        for (let i = 0; i < 6; i++) row.insertCell();
        row.cells[0].textContent = name;
        row.cells[1].textContent = id;
        commands.set(id, row);
        if ($('commands').rows.length > 100) $('commands').deleteRow(100);
    }
    // The HTTP answer and the live events race each other, so "accepted" can arrive after "completed"
    // (and "accepted" often comes twice, once from each)
    if (stage === 'accepted' && row.cells[3].textContent) return;
    if (stage === 'delivered' && row.cells[3].textContent || stage === 'accepted' && row.cells[4].textContent) {
        row.cells[stage === 'delivered' ? 2 : 3].textContent ||= new Date().toLocaleTimeString();
        return;
    }
    const time = new Date().toLocaleTimeString();
    const column = { delivered: 2, accepted: 3, completed: 4 }[stage];
    if (column && !row.cells[column].textContent) row.cells[column].textContent = time;
    if (note || stage === 'delivered') row.cells[5].textContent = note;
    row.cells[5].classList.toggle('wrong', stage === 'rejected' || stage === 'failed');
    $('last-command').textContent = `Last command, ${name}: ` + ({
        created: 'sending', delivered: 'delivered', accepted: 'delivered and accepted', completed: 'delivered, accepted and completed',
        rejected: 'delivered, but refused. ' + note, failed: 'failed. ' + note, retry: note,
    }[stage]) + (/[.]$/.test(note) ? '' : '.');
    if (stage !== 'created') addEvent(`${name} (${id}) ${stage}${note ? ': ' + note : ''}`, stage === 'rejected' || stage === 'failed');
}

/* ------------------------------ benchmark page ------------------------------ */

const short = (ms) => ms.toFixed(ms < 10 ? 1 : 0);
const NAMES = { serial: 'USB serial', tcp: 'TCP', udp: 'UDP', mqtt_qos0: 'MQTT QoS 0', mqtt_qos1: 'MQTT QoS 1', modbus: 'Modbus TCP' };

/* results/normal_summary.csv: average, slowest run (both ms) and answered within 1 s, over 18 runs of 500 messages */
const SAVED = [['serial', 16.3, 27, 100], ['tcp', 19.5, 34, 100], ['modbus', 23, 38, 99.97], ['udp', 32.1, 164, 99.3], ['mqtt_qos1', 42.7, 92, 100], ['mqtt_qos0', 63.1, 166, 99.5]];

function drawBenchmark() {
    let rows = SAVED;
    if (runs.length) {
        const mean = (list, key) => list.reduce((sum, r) => sum + (r[key] || 0), 0) / list.length;
        rows = Object.keys(NAMES).map((t) => [t, runs.filter((r) => r.transport === t)]).filter(([, list]) => list.length)
            .map(([t, list]) => [t, mean(list, 'avg_latency_ms'), Math.max(...list.map((r) => r.avg_latency_ms || 0)), mean(list, 'success_pct')]);
        rows.sort((x, y) => x[1] - y[1]);
    }
    const wifi = rows.filter((r) => r[0] !== 'serial');
    const best = wifi[0] || rows[0];
    $('bm-headline').textContent = `${short(best[1])} ms on ${NAMES[best[0]]}`;
    $('bm-detail').textContent = (wifi.length > 1 ? `The fastest of ${wifi.length} protocols over Wi-Fi. ` : 'The average round trip. ') +
        (runs.length ? `From ${runs.length} run${runs.length > 1 ? 's' : ''} in this session.` : 'Saved results of 24 December, 500 messages in each run.');
    const top = Math.max(1, ...rows.map((r) => r[2]));
    $('columns').className = rows.length < 4 ? 'few' : '';
    $('columns').innerHTML = rows.map(([t, avg, worst, ok]) => {
        const solid = Math.round(avg / top * 320), extra = Math.round((worst - avg) / top * 320);
        const answered = ok >= 100 ? '100' : ok.toFixed(ok > 99.9 ? 2 : 1);
        return `<div class="column ${t === best[0] ? 'best' : ''}" role="img" aria-label="${NAMES[t]}: average ${avg.toFixed(1)} ms, slowest run ${worst.toFixed(0)} ms, ${answered}% answered">` +
            `<small>slowest run ${short(worst)} ms</small><div class="extra" style="height:${extra}px"></div><div class="solid-part" style="height:${solid}px"></div>` +
            `<b>${short(avg)} <span>ms</span></b><strong>${NAMES[t]}</strong>${answered}% answered</div>`;
    }).join('');
}

function drawBenchmarkStatus() {
    const busy = status && (status.state === 'running' || status.state === 'paused' || status.state === 'fault');
    const [m, r] = [number('bm-count'), number('bm-reps')];
    const minutes = ($('bm-transport').value === 'all' ? 6 : 1) * 3 * r * (m / 10 + m / 50 + 1.4) / 60;
    $('btn-bm').textContent = benchRunning ? 'Stop' : 'Start, ' + (minutes < 1 ? 'under 1 min' : `about ${Math.round(minutes)} min`);
    $('btn-bm').disabled = !online || busy;
    $('bm-status').textContent = benchRunning ? `Running, ${runs.length} runs received. ESP32 A cannot make parts until it has finished.`
        : busy ? 'Finish or stop the batch first.' : '';
}

function onBenchmarkResult(m) {
    benchRunning = true;
    runs.push(m);
    const row = $('bm-rows').insertRow(0);
    const ms = (v) => v === null || v === undefined ? '' : Number(v).toFixed(1) + ' ms';
    for (const text of [runs.length, NAMES[m.transport] || m.transport, `${m.payload_bytes} bytes`, `${m.requested_rate} per s`, m.fault,
        ms(m.avg_latency_ms), ms(m.max_latency_ms), ms(m.jitter_ms), `${m.success_pct}%`, m.dropped, m.recovery_s ? m.recovery_s + ' s' : '']) {
        row.insertCell().textContent = text;
    }
    $('bm-runs').hidden = false;
    addEvent(`Benchmark run ${runs.length}: ${NAMES[m.transport] || m.transport}, average ${ms(m.avg_latency_ms)}, ${m.dropped} dropped`);
    drawBenchmark();
    drawBenchmarkStatus();
}

$('bm-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (benchRunning) { send('benchmark/stop'); return; }
    if (status.mode !== 'benchmark' && !await send('mode', { mode: 'benchmark' })) return;
    runs.length = 0;
    $('bm-rows').innerHTML = '';
    send('benchmark/start', { transport: $('bm-transport').value, fault: $('bm-fault').value, count: number('bm-count'), repetitions: number('bm-reps') });
});
$('bm-form').addEventListener('input', drawBenchmarkStatus);

/* ------------------------------ log page ------------------------------ */

function addEvent(text, wrong = false) {
    const li = document.createElement('li');
    li.innerHTML = `<time>${new Date().toLocaleTimeString()}</time>`;
    li.append(text);
    li.classList.toggle('wrong', wrong);
    $('events').prepend(li);
    if ($('events').children.length > 500) $('events').lastElementChild.remove();
}

function showDevices() {
    $('devices').textContent = Object.entries({ 'ESP32 A': status.devices.esp32_a, 'ESP32 B': status.devices.esp32_b }).map(([name, d]) =>
        d.connected ? `${name} is connected, last heartbeat ${(d.heartbeat_age_ms / 1000).toFixed(1)} s ago.` : `${name} is not connected.`).join(' ') +
        (status.params.N ? ` The rule in use: reject when (part number + ${status.params.K}) divides by ${status.params.N}.` : ' No rule has been sent yet.');
}

function download(name, header, rows) {
    const text = [header, ...rows].map((r) => r.join(',')).join('\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
    a.download = name;
    a.click();
}
$('btn-parts-csv').addEventListener('click', () => download('parts.csv', ['part_id', 'job_id', 'verdict', 'made_to_inspected_ms', 'time'], partLog));
$('btn-bm-csv').addEventListener('click', () => {   // the column names tools/plot_benchmarks.py reads
    const cols = ['transport', 'repetition', 'payload_bytes', 'requested_rate', 'achieved_rate', 'fault', 'count', 'avg_latency_ms', 'median_latency_ms',
        'p95_latency_ms', 'max_latency_ms', 'stdev_ms', 'jitter_ms', 'goodput_bytes_s', 'throughput_pps', 'success_pct', 'dropped', 'corrupted', 'duplicates',
        'out_of_order', 'late', 'recovery_s', 'modbus_transactions'];
    download('benchmark.csv', cols, runs.map((r) => cols.map((c) => r[c] ?? '')));
});

/* ------------------------------ connection and pages ------------------------------ */

function setOnline(value) {
    online = value;
    const mqtt = client.getTransport() === 'mqtt';
    $('link-text').textContent = !value ? 'Not connected' : mqtt ? 'Connected by MQTT as operator' : 'Connected by HTTP and WebSocket';
    if (status) { draw(); return; }
    $('headline').textContent = value ? 'Connected' : 'No connection';
    $('detail').textContent = value ? 'Waiting for the first status'
        : mqtt ? 'The broker did not let us in. Check the password on the Log page.' : 'The gateway is not answering. Is it running?';
}

function connect() {
    if (client) client.disconnect();
    client = new OperatorClient({
        host: $('host').value.trim() || 'localhost', port: number('port') || 8081, transport: $('link').value,
        timeoutMs: 500, maxRetries: 3, heartbeatTimeoutMs: 3000,
        mqtt: { username: 'operator', password: $('password').value },
    });
    const mine = client;                            // ignore late events of a client we have replaced
    const on = (event, handler) => mine.on(event, (data) => { if (client === mine) handler(data); });

    on('ws_connected', () => { setOnline(true); addEvent('Connected to the gateway'); });
    on('ws_disconnected', () => { if (online) addEvent('Connection to the gateway lost', true); setOnline(false); });
    on('ws_error', () => setOnline(false));
    on('heartbeat_timeout', () => setOnline(false));
    on('status', (s) => { statusAt = Date.now(); if (!online) setOnline(true); showStatus(s); });
    on('part_event', (m) => { if (status) onPart(m); });
    on('batch_complete', (m) => { report = m; addEvent(`Batch complete: ${m.accepted} accepted, ${m.rejected} rejected`); draw(); });
    on('fault', (m) => { faultText = faultWords(m); addEvent(`Fault ${m.code} (${m.device}): ${m.message}`, true); draw(); });
    on('benchmark_result', onBenchmarkResult);

    on('cmd_created', (c) => setCommand(c.cmd_id, c.cmd, 'created'));
    on('cmd_delivered', (c) => setCommand(c.cmd_id, c.cmd, 'delivered', c.attempt > 1 ? `try ${c.attempt}` : ''));
    on('cmd_accepted', (c) => setCommand(c.cmd_id, c.cmd, 'accepted', c.duplicate ? 'a repeat, not run twice' : ''));
    on('cmd_completed', (c) => setCommand(c.cmd_id, c.cmd, 'completed'));
    on('cmd_rejected', (c) => setCommand(c.cmd_id, c.cmd, 'rejected', c.error.message));
    on('cmd_failed', (c) => setCommand(c.cmd_id, c.cmd, 'failed', c.error ? c.error.message : 'no answer'));
    on('cmd_retry', (c) => setCommand(c.cmd_id, c.cmd, 'retry', `no answer, try ${c.nextAttempt}`));
    on('cmd_event', (c) => {                        // also sent for commands of other operators
        if (c.cmd === 'benchmark/start') benchRunning = c.stage === 'accepted' || (benchRunning && c.stage === 'delivered');
        if (status) draw();
    });
    client.connect();
}

function faultWords(m) {
    const board = { esp32_a: 'ESP32 A', esp32_b: 'ESP32 B' }[m.device] || 'The gateway';
    if (m.code === 'HEARTBEAT_LOST' || m.code === 'RETRIES_EXHAUSTED') {
        return `${board} stopped answering. Check its ${m.device === 'esp32_a' ? 'USB cable' : 'power and Wi-Fi'}.`;
    }
    return `${board}: ${m.message}`;
}

$('link-form').addEventListener('submit', (e) => { e.preventDefault(); status = null; clearParts(); connect(); });

for (const button of document.querySelectorAll('nav button')) {
    button.addEventListener('click', () => {
        for (const b of document.querySelectorAll('nav button')) {
            if (b === button) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
            $('page-' + b.dataset.page).hidden = b !== button;
        }
    });
}

$('host').value = window.location.hostname || 'localhost';
$('port').value = window.location.port || 8081;
drawBenchmark();
connect();
