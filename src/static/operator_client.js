/**
 * MCT 431 Industrial Networks - Milestone 2
 * Operator Communication Layer (Person 3)
 *
 * Dual-transport client preserving the exact Milestone 1 event contract so
 * app.js / HMI requires no rewrite:
 *  - Transport 1: HTTP commands + WebSocket live telemetry ('http')
 *  - Transport 2: MQTT commands + live telemetry over WebSocket ('mqtt')
 *
 * Preserves:
 *  - Unique 32-bit cmd_id, ACK timeouts & bounded retries (Req VII, VIII)
 *  - Strict 3-Event Lifecycle: (1) Delivered, (2) Accepted, (3) Completed
 *  - Heartbeat / stale-data watchdog (Req IX)
 *  - Auth / malformed command rejection handling (Req X)
 *  - Normalized events: status, part_event, cmd_event, cmd_created,
 *    cmd_delivered, cmd_accepted, cmd_completed, cmd_rejected, cmd_retry,
 *    cmd_failed, batch_complete, fault, benchmark_result, heartbeat_timeout, log
 */

const DEFAULT_MQTT_TOPICS = {
    cmdPrefix: 'mct431/cmd/',
    reply: 'mct431/reply',
    status: 'mct431/status',
    events: 'mct431/events'
};

class OperatorClient {
    /**
     * @param {Object} options
     * @param {string} [options.host] - Gateway IP/hostname
     * @param {number} [options.port=8080] - Gateway HTTP/WS port (pass 8081 when locked by team)
     * @param {'http'|'mqtt'} [options.transport='http'] - Active transport adapter
     * @param {number} [options.timeoutMs=500] - ACK timeout in ms
     * @param {number} [options.maxRetries=3] - Bounded retries on timeout/network failure
     * @param {number} [options.heartbeatTimeoutMs=3000] - Stale telemetry threshold in ms
     * @param {Object} [options.mqtt] - MQTT configuration (used when transport === 'mqtt')
     * @param {string} [options.mqtt.url] - MQTT-over-WS URL (e.g. 'ws://host:9001')
     * @param {string} [options.mqtt.clientId] - MQTT client ID
     * @param {string} [options.mqtt.username] - MQTT username (Req X auth)
     * @param {string} [options.mqtt.password] - MQTT password (Req X auth)
     * @param {0|1} [options.mqtt.qos=1] - QoS for commands/subscriptions
     * @param {Object} [options.mqtt.topics] - Topic overrides matching DEFAULT_MQTT_TOPICS
     * @param {Object} [options.mqtt.client] - Optional pre-built/mock MQTT client
     */
    constructor(options = {}) {
        this.host = options.host || (typeof window !== 'undefined' && window.location.hostname ? window.location.hostname : 'localhost');
        this.port = options.port !== undefined ? options.port : 8080;
        this.transport = options.transport === 'mqtt' ? 'mqtt' : 'http';
        this.timeoutMs = options.timeoutMs || 500;
        this.maxRetries = options.maxRetries !== undefined ? options.maxRetries : 3;
        this.heartbeatTimeoutMs = options.heartbeatTimeoutMs || 3000;

        this.baseUrl = `http://${this.host}:${this.port}`;
        this.wsUrl = `ws://${this.host}:${this.port}/ws`;

        const mqttOpts = options.mqtt || {};
        this.mqttConfig = {
            url: mqttOpts.url || `ws://${this.host}:9001`,
            clientId: mqttOpts.clientId || `operator-ui-${Math.random().toString(16).slice(2, 8)}`,
            username: mqttOpts.username || null,
            password: mqttOpts.password || null,
            qos: mqttOpts.qos !== undefined ? mqttOpts.qos : 1,
            topics: { ...DEFAULT_MQTT_TOPICS, ...(mqttOpts.topics || {}) },
            client: mqttOpts.client || null
        };

        // 32-bit unsigned command ID generator (stays below gateway internal base 0xF0000000)
        // starts from the clock, so reloading the page does not reuse the IDs of earlier commands
        this._nextCmdId = (Date.now() % 0xE0000000) + 1;

        // Active command tracker: Map<cmd_id, CommandRecord>
        this.commands = new Map();

        // Pending MQTT request/response queries (status / report)
        this._pendingQueries = new Map();

        // Transport connection state
        this.ws = null;
        this.wsConnected = false;
        this.mqttClient = null;
        this.mqttConnected = false;
        this.lastHeartbeatTs = 0;
        this.heartbeatTimer = null;
        this.reconnectTimer = null;
        this.shouldReconnect = true;

        // Latest cached gateway status
        this.latestStatus = null;

        // Event callbacks registry: Map<eventName, Set<Function>>
        this.listeners = new Map();

        // Start heartbeat watchdog
        this._startHeartbeatWatchdog();
    }

    // ==========================================
    // Event System
    // ==========================================

    on(event, callback) {
        if (!this.listeners.has(event)) {
            this.listeners.set(event, new Set());
        }
        this.listeners.get(event).add(callback);
        return () => this.off(event, callback);
    }

    off(event, callback) {
        if (this.listeners.has(event)) {
            this.listeners.get(event).delete(callback);
        }
    }

    emit(event, ...args) {
        if (this.listeners.has(event)) {
            for (const cb of this.listeners.get(event)) {
                try {
                    cb(...args);
                } catch (err) {
                    console.error(`[OperatorClient] Error in listener for event '${event}':`, err);
                }
            }
        }
    }

    getTransport() {
        return this.transport;
    }

    isConnected() {
        return this.transport === 'mqtt' ? this.mqttConnected : this.wsConnected;
    }

    /**
     * Switch between 'http' and 'mqtt' without recreating listeners.
     */
    setTransport(transport, mqttOptions = null) {
        const next = transport === 'mqtt' ? 'mqtt' : 'http';
        if (mqttOptions) {
            this.mqttConfig = {
                ...this.mqttConfig,
                ...mqttOptions,
                topics: { ...this.mqttConfig.topics, ...(mqttOptions.topics || {}) }
            };
        }
        if (next === this.transport && this.isConnected()) {
            return;
        }
        this.disconnect();
        this.transport = next;
        this.emit('transport_changed', { transport: this.transport });
        this.emit('log', { level: 'info', message: `Transport switched to ${this.transport.toUpperCase()}` });
        this.connect();
    }

    // ==========================================
    // Command ID & 3-Event Lifecycle Management
    // ==========================================

    generateCmdId() {
        const id = this._nextCmdId;
        this._nextCmdId = (this._nextCmdId + 1) >>> 0;
        if (this._nextCmdId === 0 || this._nextCmdId >= 0xF0000000) {
            this._nextCmdId = 1;
        }
        return id;
    }

    /**
     * Execute a command over the active transport ('http' or 'mqtt') with
     * bounded retries and strict 3-stage lifecycle tracking.
     */
    async sendCommand(endpoint, cmdName, payload = {}, customCmdId = null) {
        const cmd_id = customCmdId !== null ? customCmdId : this.generateCmdId();
        const requestBody = { ...payload, cmd_id };

        const record = {
            cmd_id,
            cmd: cmdName,
            endpoint,
            transport: this.transport,
            payload: requestBody,
            stage: 'pending',
            retriesLeft: this.maxRetries,
            attempts: 0,
            createdAt: Date.now(),
            deliveredAt: null,
            acceptedAt: null,
            completedAt: null,
            error: null,
            duplicate: false,
            deferredAccepted: null,
            deferredCompleted: null,
            _ackTimer: null
        };

        const acceptedPromise = new Promise((resolve, reject) => {
            record.deferredAccepted = { resolve, reject };
        });

        const completedPromise = new Promise((resolve, reject) => {
            record.deferredCompleted = { resolve, reject };
        });

        record.promises = {
            accepted: acceptedPromise,
            completed: completedPromise
        };

        this.commands.set(cmd_id, record);
        this.emit('cmd_created', { cmd_id, cmd: cmdName, transport: this.transport, payload: requestBody });

        if (this.transport === 'mqtt') {
            this._executeMqttWithRetry(record);
        } else {
            this._executeHttpWithRetry(record);
        }

        return record;
    }

    // ------------------------------------------
    // HTTP Transport Adapter
    // ------------------------------------------

    async _executeHttpWithRetry(record) {
        const url = `${this.baseUrl}${record.endpoint}`;

        while (record.attempts <= this.maxRetries) {
            record.attempts++;
            const attemptNum = record.attempts;

            try {
                this.emit('log', {
                    level: 'info',
                    message: `[HTTP] Sending ${record.cmd} (cmd_id: ${record.cmd_id}, attempt: ${attemptNum}/${this.maxRetries + 1})`
                });

                const controller = new AbortController();
                const timeoutId = setTimeout(() => controller.abort(), this.timeoutMs);

                const response = await fetch(url, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'Accept': 'application/json'
                    },
                    body: JSON.stringify(record.payload),
                    signal: controller.signal
                });

                clearTimeout(timeoutId);

                // STAGE 1: DELIVERED (HTTP response received from Gateway)
                record.deliveredAt = Date.now();
                record.stage = 'delivered';
                this.emit('cmd_delivered', {
                    cmd_id: record.cmd_id,
                    cmd: record.cmd,
                    transport: 'http',
                    attempt: attemptNum,
                    status: response.status
                });

                const data = await response.json();

                if (response.ok && data.ok) {
                    this._markAccepted(record, data, Boolean(data.duplicate));
                    return;
                } else {
                    const errorObj = data.error || { code: `HTTP_${response.status}`, message: data.message || 'Rejected' };
                    this._markRejected(record, errorObj, response.status);
                    return; // Final rejection — never retry
                }
            } catch (err) {
                const isTimeout = err.name === 'AbortError';
                this.emit('log', {
                    level: 'warn',
                    message: `[HTTP] Attempt ${attemptNum} failed for cmd_id ${record.cmd_id}: ${isTimeout ? 'ACK Timeout (' + this.timeoutMs + 'ms)' : err.message}`
                });

                if (attemptNum <= this.maxRetries) {
                    this.emit('cmd_retry', {
                        cmd_id: record.cmd_id,
                        cmd: record.cmd,
                        transport: 'http',
                        attempt: attemptNum,
                        nextAttempt: attemptNum + 1,
                        reason: isTimeout ? 'TIMEOUT' : 'NETWORK_ERROR'
                    });
                    await new Promise(r => setTimeout(r, 50));
                } else {
                    this._markFailed(record, 'RETRIES_EXHAUSTED', `No ACK received after ${this.maxRetries + 1} attempts`);
                }
            }
        }
    }

    // ------------------------------------------
    // MQTT Transport Adapter
    // ------------------------------------------

    _executeMqttWithRetry(record) {
        if (!this.mqttClient || !this.mqttConnected) {
            this._markFailed(record, 'MQTT_DISCONNECTED', 'MQTT client is not connected to broker');
            return;
        }

        const topic = `${this.mqttConfig.topics.cmdPrefix}${record.cmd}`;
        const body = JSON.stringify({
            ...record.payload,
            cmd: record.cmd,
            ts: Date.now()
        });

        const sendAttempt = () => {
            if (record.stage === 'accepted' || record.stage === 'completed' || record.stage === 'rejected' || record.stage === 'failed') {
                return;
            }

            record.attempts++;
            const attemptNum = record.attempts;

            this.emit('log', {
                level: 'info',
                message: `[MQTT] Publishing ${record.cmd} -> ${topic} (cmd_id: ${record.cmd_id}, attempt: ${attemptNum}/${this.maxRetries + 1}, qos: ${this.mqttConfig.qos})`
            });

            this.mqttClient.publish(topic, body, { qos: this.mqttConfig.qos }, (err) => {
                if (err) {
                    this.emit('log', {
                        level: 'warn',
                        message: `[MQTT] Publish failed for cmd_id ${record.cmd_id}: ${err.message}`
                    });
                    return;
                }

                // STAGE 1: DELIVERED (broker accepted publish / PUBACK)
                if (record.stage === 'pending') {
                    record.deliveredAt = Date.now();
                    record.stage = 'delivered';
                    this.emit('cmd_delivered', {
                        cmd_id: record.cmd_id,
                        cmd: record.cmd,
                        transport: 'mqtt',
                        attempt: attemptNum,
                        qos: this.mqttConfig.qos
                    });
                }
            });

            // Wait for Gateway application-level acceptance/rejection via cmd_event
            if (record._ackTimer) clearTimeout(record._ackTimer);
            record._ackTimer = setTimeout(() => {
                if (record.stage === 'accepted' || record.stage === 'completed' || record.stage === 'rejected' || record.stage === 'failed') {
                    return;
                }

                if (attemptNum <= this.maxRetries) {
                    this.emit('cmd_retry', {
                        cmd_id: record.cmd_id,
                        cmd: record.cmd,
                        transport: 'mqtt',
                        attempt: attemptNum,
                        nextAttempt: attemptNum + 1,
                        reason: 'TIMEOUT'
                    });
                    sendAttempt();
                } else {
                    this._markFailed(record, 'RETRIES_EXHAUSTED', `No MQTT acceptance ACK after ${this.maxRetries + 1} attempts`);
                }
            }, this.timeoutMs);
        };

        sendAttempt();
    }

    _markAccepted(record, data, duplicate = false) {
        if (record._ackTimer) {
            clearTimeout(record._ackTimer);
            record._ackTimer = null;
        }
        record.acceptedAt = Date.now();
        record.stage = 'accepted';
        record.duplicate = Boolean(duplicate);

        this.emit('cmd_accepted', {
            cmd_id: record.cmd_id,
            cmd: record.cmd,
            transport: record.transport,
            data,
            duplicate: record.duplicate
        });

        if (record.deferredAccepted) {
            record.deferredAccepted.resolve(data);
        }
    }

    _markRejected(record, errorObj, status = null) {
        if (record._ackTimer) {
            clearTimeout(record._ackTimer);
            record._ackTimer = null;
        }
        record.stage = 'rejected';
        record.error = errorObj;

        this.emit('cmd_rejected', {
            cmd_id: record.cmd_id,
            cmd: record.cmd,
            transport: record.transport,
            status,
            error: errorObj
        });

        const err = new Error(`${errorObj.code}: ${errorObj.message}`);
        if (record.deferredAccepted) record.deferredAccepted.reject(err);
        if (record.deferredCompleted) record.deferredCompleted.reject(err);
    }

    _markFailed(record, code, message) {
        if (record._ackTimer) {
            clearTimeout(record._ackTimer);
            record._ackTimer = null;
        }
        record.stage = 'failed';
        record.error = { code, message };

        this.emit('cmd_failed', {
            cmd_id: record.cmd_id,
            cmd: record.cmd,
            transport: record.transport,
            error: record.error
        });

        const err = new Error(message);
        if (record.deferredAccepted) record.deferredAccepted.reject(err);
        if (record.deferredCompleted) record.deferredCompleted.reject(err);
    }

    // ==========================================
    // High-Level Command APIs (Transport-Agnostic)
    // ==========================================

    async startBatch({ target_parts = 20, cycle_time_ms = 1000, inspect_time_ms = 500, cmd_id = null } = {}) {
        return this.sendCommand('/api/v1/batch/start', 'batch/start', {
            target_parts,
            cycle_time_ms,
            inspect_time_ms
        }, cmd_id);
    }

    async pauseBatch(cmd_id = null) {
        return this.sendCommand('/api/v1/batch/pause', 'batch/pause', {}, cmd_id);
    }

    async resumeBatch(cmd_id = null) {
        return this.sendCommand('/api/v1/batch/resume', 'batch/resume', {}, cmd_id);
    }

    async stopBatch(cmd_id = null) {
        return this.sendCommand('/api/v1/batch/stop', 'batch/stop', {}, cmd_id);
    }

    async setInspectionConfig({ N = 5, K = 2, cmd_id = null } = {}) {
        return this.sendCommand('/api/v1/config/inspection', 'config/inspection', {
            N,
            K
        }, cmd_id);
    }

    async clearFault(cmd_id = null) {
        return this.sendCommand('/api/v1/fault/clear', 'fault/clear', {}, cmd_id);
    }

    async setMode({ mode = 'production', cmd_id = null } = {}) {
        return this.sendCommand('/api/v1/mode', 'mode', { mode }, cmd_id);
    }

    async getStatus() {
        // Always use HTTP GET for instantaneous snapshot (mct431/status streams every second)
        if (this.transport === 'mqtt' && this.latestStatus) {
            return this.latestStatus;
        }
        const res = await fetch(`${this.baseUrl}/api/v1/status`);
        if (!res.ok) throw new Error(`HTTP ${res.status} fetching status`);
        const data = await res.json();
        this.latestStatus = data;
        return data;
    }

    async getBatchReport() {
        const res = await fetch(`${this.baseUrl}/api/v1/batch/report`);
        if (!res.ok) throw new Error(`HTTP ${res.status} fetching report`);
        return await res.json();
    }

    // ==========================================
    // Unified Connect / Disconnect
    // ==========================================

    connect() {
        if (this.transport === 'mqtt') {
            this.connectMQTT();
        } else {
            this.connectWebSocket();
        }
    }

    disconnect() {
        this.disconnectWebSocket();
        this.disconnectMQTT();
    }

    // ==========================================
    // WebSocket Client (HTTP/WS mode)
    // ==========================================

    connectWebSocket() {
        this.shouldReconnect = true;
        if (this.ws && (this.ws.readyState === WebSocket.CONNECTING || this.ws.readyState === WebSocket.OPEN)) {
            return;
        }

        try {
            this.emit('ws_connecting', { url: this.wsUrl });
            this.ws = new WebSocket(this.wsUrl);

            this.ws.onopen = () => {
                this.wsConnected = true;
                this.lastHeartbeatTs = Date.now();
                this.emit('ws_connected', { url: this.wsUrl });
                this.emit('log', { level: 'info', message: `Connected to WebSocket: ${this.wsUrl}` });
            };

            this.ws.onmessage = (event) => {
                this._handleIncomingJson(event.data, 'ws');
            };

            this.ws.onerror = (err) => {
                this.emit('ws_error', err);
            };

            this.ws.onclose = (event) => {
                this.wsConnected = false;
                this.emit('ws_disconnected', { code: event.code, reason: event.reason });
                this.emit('log', { level: 'warn', message: `WebSocket disconnected (code: ${event.code})` });

                if (this.shouldReconnect && this.transport === 'http') {
                    this._scheduleReconnect();
                }
            };
        } catch (err) {
            this.emit('ws_error', err);
            if (this.shouldReconnect && this.transport === 'http') {
                this._scheduleReconnect();
            }
        }
    }

    disconnectWebSocket() {
        this.shouldReconnect = false;
        if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
        if (this.ws) {
            this.ws.close();
            this.ws = null;
        }
        this.wsConnected = false;
    }

    _scheduleReconnect() {
        if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
        this.reconnectTimer = setTimeout(() => {
            if (this.shouldReconnect && this.transport === 'http') {
                this.emit('log', { level: 'info', message: 'Reconnecting WebSocket...' });
                this.connectWebSocket();
            }
        }, 1500);
    }

    // ==========================================
    // MQTT Client (MQTT mode)
    // ==========================================

    connectMQTT() {
        this.shouldReconnect = true;
        if (this.mqttConnected && this.mqttClient) return;

        const cfg = this.mqttConfig;
        const mqttLib = (typeof window !== 'undefined' && window.mqtt)
            ? window.mqtt
            : (typeof require === 'function' ? (() => { try { return require('mqtt'); } catch (_) { return null; } })() : null);

        if (!cfg.client && !mqttLib) {
            const msg = 'MQTT library (mqtt.js) not loaded. Include mqtt.min.js in index.html or pass options.mqtt.client.';
            this.emit('log', { level: 'error', message: msg });
            this.emit('ws_error', new Error(msg));
            return;
        }

        const connectOpts = {
            clientId: cfg.clientId,
            clean: true,
            reconnectPeriod: 1500
        };
        if (cfg.username) connectOpts.username = cfg.username;
        if (cfg.password) connectOpts.password = cfg.password;

        this.emit('ws_connecting', { url: cfg.url, transport: 'mqtt' });
        this.mqttClient = cfg.client || mqttLib.connect(cfg.url, connectOpts);

        const subscribeAll = () => {
            const t = cfg.topics;
            this.mqttClient.subscribe(t.status, { qos: 0 });
            this.mqttClient.subscribe(t.reply, { qos: 1 });
            this.mqttClient.subscribe(t.events, { qos: 1 });
        };

        this.mqttClient.on('connect', () => {
            this.mqttConnected = true;
            this.lastHeartbeatTs = Date.now();
            subscribeAll();
            // Reuse ws_connected so existing HMI badge updates without rewriting app.js
            this.emit('ws_connected', { url: cfg.url, transport: 'mqtt' });
            this.emit('mqtt_connected', { url: cfg.url, clientId: cfg.clientId });
            this.emit('log', { level: 'info', message: `Connected to MQTT broker: ${cfg.url}` });
        });

        this.mqttClient.on('message', (topic, payload) => {
            const text = typeof payload === 'string' ? payload : payload.toString();
            this._handleMqttMessage(topic, text);
        });

        this.mqttClient.on('error', (err) => {
            this.emit('ws_error', err);
            this.emit('mqtt_error', err);
            this.emit('log', { level: 'error', message: `[MQTT] Error: ${err.message || err}` });
        });

        this.mqttClient.on('close', () => {
            this.mqttConnected = false;
            this.emit('ws_disconnected', { transport: 'mqtt' });
            this.emit('mqtt_disconnected', { url: cfg.url });
            this.emit('log', { level: 'warn', message: 'MQTT connection closed' });
        });
    }

    disconnectMQTT() {
        if (this.mqttClient) {
            try {
                this.mqttClient.end(true);
            } catch (_) { /* ignore */ }
            if (!this.mqttConfig.client) {
                this.mqttClient = null;
            }
        }
        this.mqttConnected = false;
    }

    _handleMqttMessage(topic, rawJson) {
        const t = this.mqttConfig.topics;

        // Command reply from Gateway MqttBridge: {"status": 200, "ok": true, "cmd_id": ..., ...}
        if (topic === t.reply) {
            try {
                const data = typeof rawJson === 'string' ? JSON.parse(rawJson) : rawJson;
                this.lastHeartbeatTs = Date.now();
                const cmd_id = data && data.cmd_id;
                const record = cmd_id !== undefined && cmd_id !== null ? this.commands.get(cmd_id) : null;
                if (!record) return;

                const status = data.status !== undefined ? data.status : (data.ok ? 200 : 400);
                if (status >= 200 && status < 300 && data.ok) {
                    this._markAccepted(record, data, Boolean(data.duplicate));
                } else {
                    const errObj = data.error || { code: `HTTP_${status}`, message: data.message || 'Rejected' };
                    this._markRejected(record, errObj, status);
                }
            } catch (err) {
                this.emit('log', { level: 'error', message: `Failed to parse MQTT reply JSON: ${err.message}` });
            }
            return;
        }

        const defaultType = topic === t.status ? 'status' : null;
        this._handleIncomingJson(rawJson, 'mqtt', defaultType);
    }

    // ==========================================
    // Normalized Event Router (Shared by WS & MQTT)
    // ==========================================

    _handleIncomingJson(rawJson, source, defaultType = null) {
        try {
            const msg = typeof rawJson === 'string' ? JSON.parse(rawJson) : rawJson;
            if (!msg) return;
            if (msg.v !== undefined && msg.v !== 1) return;

            const type = msg.type || defaultType;
            this.lastHeartbeatTs = Date.now();

            switch (type) {
                case 'status':
                    this.latestStatus = msg;
                    this.emit('status', msg);
                    break;

                case 'cmd_event':
                    this._handleCmdEvent(msg);
                    this.emit('cmd_event', msg);
                    break;

                case 'part_event':
                    this.emit('part_event', msg);
                    break;

                case 'batch_complete':
                    this.emit('batch_complete', msg);
                    break;

                case 'fault':
                    this.emit('fault', msg);
                    break;

                case 'benchmark_result':
                    this.emit('benchmark_result', msg);
                    break;

                default:
                    this.emit('unknown_message', msg);
            }
        } catch (err) {
            this.emit('log', { level: 'error', message: `Failed to parse ${source.toUpperCase()} JSON: ${err.message}` });
        }
    }

    _handleCmdEvent(msg) {
        const { cmd_id, stage, reason, duplicate, error } = msg;
        const record = this.commands.get(cmd_id);
        if (!record) return;

        if (stage === 'accepted') {
            this._markAccepted(record, msg, Boolean(duplicate));
        } else if (stage === 'completed') {
            if (record._ackTimer) {
                clearTimeout(record._ackTimer);
                record._ackTimer = null;
            }
            record.stage = 'completed';
            record.completedAt = msg.ts || Date.now();
            this.emit('cmd_completed', {
                cmd_id,
                cmd: record.cmd,
                transport: record.transport,
                ts: record.completedAt
            });
            if (record.deferredCompleted) {
                record.deferredCompleted.resolve(msg);
            }
        } else if (stage === 'rejected') {
            const errObj = error || { code: 'REJECTED', message: reason || 'Command rejected' };
            this._markRejected(record, errObj);
        } else if (stage === 'failed') {
            this._markFailed(record, 'FAILED', reason || 'Command failed downstream');
        }
    }

    // ==========================================
    // Heartbeat & Stale Data Watchdog (Req IX)
    // ==========================================

    _startHeartbeatWatchdog() {
        if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
        this.heartbeatTimer = setInterval(() => {
            if (!this.isConnected()) return;

            const timeSinceLast = Date.now() - this.lastHeartbeatTs;
            if (timeSinceLast > this.heartbeatTimeoutMs) {
                this.emit('heartbeat_timeout', {
                    timeSinceLastMs: timeSinceLast,
                    limitMs: this.heartbeatTimeoutMs,
                    transport: this.transport,
                    message: `Gateway heartbeat lost (${timeSinceLast} ms > ${this.heartbeatTimeoutMs} ms limit)`
                });
                this.emit('log', {
                    level: 'error',
                    message: `[WATCHDOG] Stale telemetry (${this.transport}): No message for ${timeSinceLast}ms`
                });
            }
        }, 1000);
    }
}

// Support CommonJS and Browser global
if (typeof module !== 'undefined' && module.exports) {
    module.exports = { OperatorClient, DEFAULT_MQTT_TOPICS };
} else if (typeof window !== 'undefined') {
    window.OperatorClient = OperatorClient;
}
