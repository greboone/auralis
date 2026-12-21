/**
 * Auralis - Frontend Logic & Real-time Canvas VU-Meters
 */

// Application State
let mixerState = null;
let hardwareDevices = { sinks: [], sources: [] };
let virtualStripsDef = [];
let liveApps = [];
let systemDefaults = null;
let networkStream = null;
let ws = null;
let activeDspStripId = 'mic1';

// Peak Meter State with Peak Hold
const peakMeters = {};
const peakHold = {};
const displayedPeaks = {};
const PEAK_HOLD_DURATION_MS = 600;
const PEAK_DECAY_RATE = 0.04;

// Audio peak to perceived VU fraction (-54 dB to 0 dB)
function peakToVuFraction(linear) {
  if (!linear || linear <= 0.0004) return 0.0;
  const db = 20 * Math.log10(Math.min(1.0, linear));
  const norm = (db + 54) / 54;
  return Math.max(0, Math.min(1.0, norm));
}

// Volume to dB Conversion Helpers
function volumeToDb(vol) {
  if (vol <= 0.001) return '-inf';
  const db = 20 * Math.log10(vol);
  return db >= 0 ? `+${db.toFixed(1)} dB` : `${db.toFixed(1)} dB`;
}

// Initialize Application
document.addEventListener('DOMContentLoaded', () => {
  setupEventListeners();
  startVuAnimationLoop();
  fetchInitialState();
  initWebSocket();
});

// Immediate HTTP fetch so page NEVER stays blank
function fetchInitialState() {
  fetch('/api/state')
    .then(res => res.json())
    .then(data => {
      if (data && data.state) {
        mixerState = data.state;
        hardwareDevices = data.hardware || { sinks: [], sources: [] };
        virtualStripsDef = data.virtual_strips_def || [];
        liveApps = data.apps || [];
        systemDefaults = data.system_defaults || null;
        networkStream = data.network_stream || null;
        renderAllStrips();
        renderSystemDefaults();
        updateNetworkStreamUi();
        updateFooterLatencyInfo();
        updateActiveAppsCount();
        renderAppRouterList();
      }
    })
    .catch(err => {
      console.warn('Initial REST fetch failed, waiting for WebSocket:', err);
    });

  // Also query defaults explicitly as a backup
  fetch('/api/defaults')
    .then(res => res.json())
    .then(data => {
      if (data) {
        systemDefaults = data;
        renderSystemDefaults();
      }
    })
    .catch(() => {});
}

// WebSocket Connection
function initWebSocket() {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsUrl = `${protocol}//${window.location.host}/ws`;
  
  ws = new WebSocket(wsUrl);

  ws.onopen = () => {
    updateConnectionStatus(true);
  };

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === 'init') {
        mixerState = msg.data.state;
        hardwareDevices = msg.data.hardware || { sinks: [], sources: [] };
        virtualStripsDef = msg.data.virtual_strips_def || [];
        liveApps = msg.data.apps || [];
        systemDefaults = msg.data.system_defaults || null;
        networkStream = msg.data.network_stream || null;
        renderAllStrips();
        renderSystemDefaults();
        updateNetworkStreamUi();
        updateFooterLatencyInfo();
        updateActiveAppsCount();
        renderAppRouterList();
      } else if (msg.type === 'peaks') {
        updatePeakValues(msg.peaks);
      } else if (msg.type === 'state_update') {
        mixerState = msg.state;
        syncUiControls();
      } else if (msg.type === 'network_stream_update') {
        networkStream = msg.network_stream || networkStream;
        if (msg.state) {
          mixerState = msg.state;
        }
        updateNetworkStreamUi();
      } else if (msg.type === 'defaults_update') {
        systemDefaults = msg.defaults;
        renderSystemDefaults();
      } else if (msg.type === 'hardware_update') {
        if (msg.hardware) {
          hardwareDevices = msg.hardware;
        }
        if (msg.system_defaults) {
          systemDefaults = msg.system_defaults;
        }
        updateAllDeviceDropdowns(hardwareDevices);
      } else if (msg.type === 'apps_update') {
        liveApps = msg.apps || [];
        updateActiveAppsCount();
        renderAppRouterList();
      } else if (msg.type === 'quality_update') {
        if (mixerState) {
          if (msg.kind === 'output' && mixerState.outputs && mixerState.outputs[msg.target_id]) {
            mixerState.outputs[msg.target_id].quality = msg.quality;
          } else if (msg.kind === 'input' && mixerState.inputs && mixerState.inputs[msg.target_id]) {
            mixerState.inputs[msg.target_id].quality = msg.quality;
          }
        }
        updateStripQualityBadges();
      } else if (msg.type === 'global_quality_update') {
        if (mixerState) {
          mixerState.global_quality = msg.global_quality;
        }
        updateStripQualityBadges();
        updateFooterLatencyInfo();
      }
    } catch (err) {
      console.error('Error parsing WS message:', err);
    }
  };

  ws.onclose = () => {
    updateConnectionStatus(false);
    setTimeout(initWebSocket, 2000);
  };

  ws.onerror = () => {
    updateConnectionStatus(false);
  };
}

function updateConnectionStatus(connected) {
  const statusEl = document.getElementById('connectionStatus');
  if (!statusEl) return;
  if (connected) {
    statusEl.classList.add('active');
    statusEl.querySelector('.status-text').textContent = 'CONECTADO AO PIPEWIRE';
  } else {
    statusEl.classList.remove('active');
    statusEl.querySelector('.status-text').textContent = 'RECONECTANDO...';
  }
}

function updatePeakValues(rawPeaks) {
  const now = Date.now();
  for (const [stripId, val] of Object.entries(rawPeaks)) {
    peakMeters[stripId] = val;

    if (!peakHold[stripId] || val >= peakHold[stripId].value) {
      peakHold[stripId] = { value: val, time: now };
    } else if (now - peakHold[stripId].time > PEAK_HOLD_DURATION_MS) {
      peakHold[stripId].value = Math.max(0, peakHold[stripId].value - PEAK_DECAY_RATE);
    }
  }
}

// ==========================================================================
// System Defaults Banner (Linux Mint Integration)
// ==========================================================================

function renderSystemDefaults() {
  if (!systemDefaults) return;

  const badge = document.getElementById('defaultsBadge');
  const statusText = document.getElementById('defaultsStatusText');
  const chipSink = document.getElementById('chipDefaultSink');
  const chipSource = document.getElementById('chipDefaultSource');
  const selSink = document.getElementById('selectDefaultSink');
  const selSource = document.getElementById('selectDefaultSource');

  const isSinkVm = !!systemDefaults.is_vm_sink;
  const isSourceVm = !!systemDefaults.is_vm_source;

  // 1. Overall Badge Status
  if (badge && statusText) {
    if (isSinkVm && isSourceVm) {
      badge.classList.add('is-vm');
      statusText.textContent = 'Auralis é o Dispositivo Padrão do Linux Mint (Saída e Microfone)';
    } else if (isSinkVm) {
      badge.classList.remove('is-vm');
      statusText.textContent = 'Auralis ativo na Saída (Microfone usa outro dispositivo)';
    } else if (isSourceVm) {
      badge.classList.remove('is-vm');
      statusText.textContent = 'Auralis ativo no Microfone (Saída usa outro dispositivo)';
    } else {
      badge.classList.remove('is-vm');
      statusText.textContent = 'Auralis não é o padrão atual (Outro dispositivo em uso no sistema)';
    }
  }

  // 2. Active Chip Labels
  const activeSinkName = systemDefaults.default_sink;
  const activeSourceName = systemDefaults.default_source;

  const foundSink = (systemDefaults.sinks || []).find(s => s.name === activeSinkName);
  if (chipSink) {
    chipSink.textContent = foundSink ? foundSink.desc : activeSinkName;
  }

  const foundSource = (systemDefaults.sources || []).find(s => s.name === activeSourceName);
  if (chipSource) {
    chipSource.textContent = foundSource ? foundSource.desc : activeSourceName;
  }

  // 3. Populate Sinks Dropdown
  if (selSink) {
    let html = '';
    const vmSinks = (systemDefaults.sinks || []).filter(s => s.is_vm);
    const hwSinks = (systemDefaults.sinks || []).filter(s => !s.is_vm);

    html += '<optgroup label="Canais Auralis">';
    vmSinks.forEach(s => {
      const selected = s.name === activeSinkName ? 'selected' : '';
      const marker = s.name === activeSinkName ? ' ✓ (Em Uso)' : '';
      html += `<option value="${s.name}" ${selected}>${s.desc}${marker}</option>`;
    });
    html += '</optgroup>';

    html += '<optgroup label="Dispositivos de Hardware / Fones / Caixas">';
    hwSinks.forEach(s => {
      const selected = s.name === activeSinkName ? 'selected' : '';
      const marker = s.name === activeSinkName ? ' ✓ (Em Uso)' : '';
      html += `<option value="${s.name}" ${selected}>${s.desc}${marker}</option>`;
    });
    html += '</optgroup>';

    selSink.innerHTML = html;
  }

  // 4. Populate Sources Dropdown
  if (selSource) {
    let html = '';
    const vmSources = (systemDefaults.sources || []).filter(s => s.is_vm);
    const hwSources = (systemDefaults.sources || []).filter(s => !s.is_vm);

    html += '<optgroup label="Microfone Virtual Auralis">';
    vmSources.forEach(s => {
      const selected = s.name === activeSourceName ? 'selected' : '';
      const marker = s.name === activeSourceName ? ' ✓ (Em Uso)' : '';
      html += `<option value="${s.name}" ${selected}>${s.desc}${marker}</option>`;
    });
    html += '</optgroup>';

    html += '<optgroup label="Microfones Físicos">';
    hwSources.forEach(s => {
      const selected = s.name === activeSourceName ? 'selected' : '';
      const marker = s.name === activeSourceName ? ' ✓ (Em Uso)' : '';
      html += `<option value="${s.name}" ${selected}>${s.desc}${marker}</option>`;
    });
    html += '</optgroup>';

    selSource.innerHTML = html;
  }
}

// ==========================================================================
// Dynamic Device Dropdowns Updater (Seamless, In-Place, No Re-rendering)
// ==========================================================================

function updateAllDeviceDropdowns(hw) {
  if (hw) {
    hardwareDevices = hw;
  }
  if (!hardwareDevices) return;

  // 1. Update Hardware Input selects (Microfones / Sistema)
  document.querySelectorAll('select.strip-device-select[data-kind="input"]').forEach(sel => {
    const stripId = sel.dataset.strip;
    const currentVal = sel.value;
    const configuredDev = (mixerState && mixerState.inputs && mixerState.inputs[stripId]) 
      ? mixerState.inputs[stripId].device : '';
    const activeVal = currentVal || configuredDev;

    let html = '<option value="">-- Selecionar Dispositivo --</option>';
    if (hardwareDevices.sources) {
      hardwareDevices.sources.forEach(src => {
        const isSel = (src.name === activeVal);
        html += `<option value="${src.name}" ${isSel ? 'selected' : ''}>${src.desc}</option>`;
      });
    }
    sel.innerHTML = html;
    if (activeVal) {
      sel.value = activeVal;
    }
  });

  // 2. Update Master Output selects (Fones / Caixas / Bluetooth)
  document.querySelectorAll('select.strip-device-select[data-kind="output"]').forEach(sel => {
    const stripId = sel.dataset.strip;
    const currentVal = sel.value;
    const configuredDev = (mixerState && mixerState.outputs && mixerState.outputs[stripId]) 
      ? mixerState.outputs[stripId].device : '';
    const activeVal = currentVal || configuredDev;

    let html = '<option value="">-- Selecionar Saída --</option>';
    if (hardwareDevices.sinks) {
      hardwareDevices.sinks.forEach(sink => {
        const isSel = (sink.name === activeVal);
        html += `<option value="${sink.name}" ${isSel ? 'selected' : ''}>${sink.desc}</option>`;
      });
    }
    sel.innerHTML = html;
    if (activeVal) {
      sel.value = activeVal;
    }
  });

  // 3. Update System Defaults selects (Linux Mint Integration)
  if (typeof renderSystemDefaults === 'function') {
    renderSystemDefaults();
  }
}

// ==========================================================================
// Rendering Strips
// ==========================================================================

function renderAllStrips() {
  if (!mixerState) return;
  renderHardwareInputs();
  renderVirtualInputs();
  renderMasterOutputs();
}

// 1. Hardware Inputs (Mic 1, Mic 2, Mic 3, Entrada 4 / Audio do Sistema)
function renderHardwareInputs() {
  const container = document.getElementById('hardwareInputsContainer');
  if (!container || !mixerState.inputs) return;
  container.innerHTML = '';

  const inputs = [
    { id: 'mic1', defaultLabel: 'MICROFONE 1' },
    { id: 'mic2', defaultLabel: 'MICROFONE 2' },
    { id: 'mic3', defaultLabel: 'MICROFONE 3' },
    { id: 'mic4', defaultLabel: 'ENTRADA 4 / SISTEMA' }
  ];

  inputs.forEach(item => {
    const data = mixerState.inputs[item.id];
    if (!data) return;

    const strip = document.createElement('div');
    strip.className = 'mixer-strip';
    strip.id = `strip-${item.id}`;

    let optionsHtml = `<option value="">-- Selecionar Dispositivo --</option>`;
    if (hardwareDevices && hardwareDevices.sources) {
      hardwareDevices.sources.forEach(src => {
        const selected = src.name === data.device ? 'selected' : '';
        optionsHtml += `<option value="${src.name}" ${selected}>${src.desc}</option>`;
      });
    }

    const rA1 = data.routes && data.routes.A1;
    const rA2 = data.routes && data.routes.A2;
    const rA3 = data.routes && data.routes.A3;
    const rA4 = data.routes && data.routes.A4;
    const rB1 = data.routes && data.routes.B1;
    const rNET = data.routes && data.routes.NET;

    const isSystemIn = item.id === 'mic4';
    const tagHtml = isSystemIn 
      ? `<div style="font-size:9px; color:var(--accent-cyan); font-family:var(--font-mono); font-weight:700;">ÁUDIO DO SISTEMA</div>`
      : '';

    strip.innerHTML = `
      <div class="strip-header">
        <span class="strip-title" title="${data.label || item.defaultLabel}">${data.label || item.defaultLabel}</span>
        ${tagHtml}
        <select class="strip-device-select" data-kind="input" data-strip="${item.id}" title="Dispositivo de entrada física / sistema">
          ${optionsHtml}
        </select>
        ${(data.device && (data.is_online === false || !(hardwareDevices.sources || []).some(s => s.name === data.device))) ? '<div class="strip-offline-badge" title="Dispositivo offline ou desconectado. Rotas em pausa.">⚠️ OFFLINE</div>' : ''}
        <div class="strip-quality-badge" data-kind="input" data-strip="${item.id}" title="Configurar Qualidade de Áudio e Latência / Buffer">
          ${formatQualityBadge(data.quality)}
        </div>
        <button class="strip-dsp-btn" data-strip="${item.id}">🎚️ FX / DSP</button>
      </div>

      <!-- Routing Matrix (A1, A2, A3, A4, B1, NET) -->
      <div class="routing-matrix">
        <button class="btn-route btn-route-a1 ${rA1 ? 'active' : ''}" data-type="input" data-strip="${item.id}" data-bus="A1" title="Ouvir no Fone Wireless 1 (A1)">A1</button>
        <button class="btn-route btn-route-a2 ${rA2 ? 'active' : ''}" data-type="input" data-strip="${item.id}" data-bus="A2" title="Ouvir no Fone Wireless 2 (A2)">A2</button>
        <button class="btn-route btn-route-a3 ${rA3 ? 'active' : ''}" data-type="input" data-strip="${item.id}" data-bus="A3" title="Ouvir no Fone P2 Placa Mãe (A3)">A3</button>
        <button class="btn-route btn-route-a4 ${rA4 ? 'active' : ''}" data-type="input" data-strip="${item.id}" data-bus="A4" title="Ouvir no Fone Bluetooth / Aux (A4)">A4</button>
        <button class="btn-route btn-route-b1 ${rB1 ? 'active' : ''}" data-type="input" data-strip="${item.id}" data-bus="B1" title="Enviar para Microfone Virtual / Broadcast (B1)">B1</button>
        <button class="btn-route btn-route-net ${rNET ? 'active' : ''}" data-type="input" data-strip="${item.id}" data-bus="NET" title="Transmitir na Rede Local / Celular (Simple Protocol Player)">NET</button>
      </div>

      <!-- Solo / Mute -->
      <div class="strip-aux-controls">
        <button class="btn-solo ${data.solo ? 'active' : ''}" data-type="input" data-strip="${item.id}">S</button>
        <button class="btn-mute ${data.mute ? 'active' : ''}" data-type="input" data-strip="${item.id}">M</button>
      </div>

      <!-- Fader and VU Meter Area -->
      <div class="strip-fader-area">
        <div class="fader-scale-col">
          <span>+12</span>
          <span>+6</span>
          <span class="zero-db">0 dB</span>
          <span>-6</span>
          <span>-12</span>
          <span>-20</span>
          <span>-inf</span>
        </div>
        <div class="fader-track-col">
          <input type="range" class="fader-slider" data-type="input" data-strip="${item.id}" min="0" max="1.5" step="0.01" value="${data.volume}">
        </div>
        <div class="meter-canvas-col">
          <canvas class="vu-canvas" id="vu-${item.id}" width="12" height="110"></canvas>
        </div>
      </div>

      <div class="strip-readout">
        <span class="db-value" id="db-${item.id}">${volumeToDb(data.volume)}</span>
      </div>
    `;

    container.appendChild(strip);
  });
}

// 2. Virtual Inputs (Desktop, Game, Voice, Music, Aux)
function renderVirtualInputs() {
  const container = document.getElementById('virtualInputsContainer');
  if (!container || !mixerState.virtual_strips) return;
  container.innerHTML = '';

  const stripsList = (virtualStripsDef && virtualStripsDef.length > 0) ? virtualStripsDef : [
    { id: 'system', name: 'VM_System', label: 'Desktop / Geral' },
    { id: 'game', name: 'VM_Game', label: 'Jogos / Games' },
    { id: 'voice', name: 'VM_Voice', label: 'Voz / Discord / Chat' },
    { id: 'music', name: 'VM_Music', label: 'Música / Media' },
    { id: 'aux', name: 'VM_Aux', label: 'Sons / Aux / SFX' }
  ];

  stripsList.forEach(def => {
    const data = mixerState.virtual_strips[def.id];
    if (!data) return;

    const strip = document.createElement('div');
    strip.className = 'mixer-strip';
    strip.id = `strip-${def.id}`;

    const rA1 = data.routes && data.routes.A1;
    const rA2 = data.routes && data.routes.A2;
    const rA3 = data.routes && data.routes.A3;
    const rA4 = data.routes && data.routes.A4;
    const rB1 = data.routes && data.routes.B1;
    const rNET = data.routes && data.routes.NET;

    strip.innerHTML = `
      <div class="strip-header">
        <span class="strip-title" title="${data.label || def.label}">${data.label || def.label}</span>
        <div style="font-size:9px; color:var(--text-dim); font-family:var(--font-mono); margin-top:2px;">${def.name}</div>
      </div>

      <!-- Routing Matrix -->
      <div class="routing-matrix">
        <button class="btn-route btn-route-a1 ${rA1 ? 'active' : ''}" data-type="virtual" data-strip="${def.id}" data-bus="A1" title="Fone Wireless 1 (A1)">A1</button>
        <button class="btn-route btn-route-a2 ${rA2 ? 'active' : ''}" data-type="virtual" data-strip="${def.id}" data-bus="A2" title="Fone Wireless 2 (A2)">A2</button>
        <button class="btn-route btn-route-a3 ${rA3 ? 'active' : ''}" data-type="virtual" data-strip="${def.id}" data-bus="A3" title="Fone P2 Placa Mãe (A3)">A3</button>
        <button class="btn-route btn-route-a4 ${rA4 ? 'active' : ''}" data-type="virtual" data-strip="${def.id}" data-bus="A4" title="Fone Bluetooth / Aux (A4)">A4</button>
        <button class="btn-route btn-route-b1 ${rB1 ? 'active' : ''}" data-type="virtual" data-strip="${def.id}" data-bus="B1" title="Broadcast Mic (B1)">B1</button>
        <button class="btn-route btn-route-net ${rNET ? 'active' : ''}" data-type="virtual" data-strip="${def.id}" data-bus="NET" title="Transmitir na Rede Local / Celular (Simple Protocol Player)">NET</button>
      </div>

      <!-- Solo / Mute -->
      <div class="strip-aux-controls">
        <button class="btn-solo ${data.solo ? 'active' : ''}" data-type="virtual" data-strip="${def.id}">S</button>
        <button class="btn-mute ${data.mute ? 'active' : ''}" data-type="virtual" data-strip="${def.id}">M</button>
      </div>

      <!-- Fader and VU Meter Area -->
      <div class="strip-fader-area">
        <div class="fader-scale-col">
          <span>+12</span>
          <span>+6</span>
          <span class="zero-db">0 dB</span>
          <span>-6</span>
          <span>-12</span>
          <span>-20</span>
          <span>-inf</span>
        </div>
        <div class="fader-track-col">
          <input type="range" class="fader-slider" data-type="virtual" data-strip="${def.id}" min="0" max="1.5" step="0.01" value="${data.volume}">
        </div>
        <div class="meter-canvas-col">
          <canvas class="vu-canvas" id="vu-${def.id}" width="12" height="110"></canvas>
        </div>
      </div>

      <div class="strip-readout">
        <span class="db-value" id="db-${def.id}">${volumeToDb(data.volume)}</span>
      </div>
    `;

    container.appendChild(strip);
  });
}

// 3. Master Outputs (A1, A2, A3, A4, B1, NET)
function renderMasterOutputs() {
  const container = document.getElementById('masterOutputsContainer');
  if (!container || !mixerState.outputs) return;
  container.innerHTML = '';

  const buses = [
    { id: 'A1', label: 'A1 - FONE WIRELESS 1', isHw: true, color: 'var(--accent-cyan)' },
    { id: 'A2', label: 'A2 - FONE WIRELESS 2', isHw: true, color: 'var(--accent-blue)' },
    { id: 'A3', label: 'A3 - FONE SAÍDA P2', isHw: true, color: '#a855f7' },
    { id: 'A4', label: 'A4 - FONE BLUETOOTH / AUX', isHw: true, color: '#10b981' },
    { id: 'B1', label: 'B1 - BROADCAST VIRTUAL MIC', isHw: false, color: 'var(--accent-orange)' },
    { id: 'NET', label: 'NET - REDE / CELULAR', isHw: false, isNet: true, color: '#ec4899' }
  ];

  buses.forEach(b => {
    const data = mixerState.outputs[b.id];
    if (!data) return;

    const strip = document.createElement('div');
    strip.className = 'mixer-strip master-strip';
    strip.id = `strip-${b.id}`;

    let selectorHtml = '';
    if (b.isHw) {
      let optionsHtml = `<option value="">-- Selecionar Saída --</option>`;
      if (hardwareDevices && hardwareDevices.sinks) {
        hardwareDevices.sinks.forEach(sink => {
          const selected = sink.name === data.device ? 'selected' : '';
          optionsHtml += `<option value="${sink.name}" ${selected}>${sink.desc}</option>`;
        });
      }
      selectorHtml = `
        <select class="strip-device-select" data-kind="output" data-strip="${b.id}" title="Dispositivo de saída física">
          ${optionsHtml}
        </select>
      `;
    } else if (b.isNet) {
      const isOn = !!(networkStream && networkStream.enabled);
      const port = (networkStream && networkStream.port) || 4711;
      const clientCount = (networkStream && networkStream.client_count) || 0;
      selectorHtml = `
        <button class="strip-net-badge ${isOn ? 'active' : ''}" id="stripNetStatusBtn" title="Configurar transmissão em rede (Simple Protocol Player)">
          ${isOn ? `● AO VIVO :${port}${clientCount > 0 ? ` (${clientCount})` : ''}` : '○ REDE OFF • CONFIG'}
        </button>
        <button class="strip-net-quick-toggle ${isOn ? 'active' : ''}" id="stripNetQuickToggle" title="Ligar ou desligar transmissão TCP na rede local">
          ${isOn ? '⏹ PARAR STREAM' : '▶ LIGAR STREAM'}
        </button>
      `;
    } else {
      selectorHtml = `<div style="font-size:9px; color:var(--accent-orange); font-family:var(--font-mono); padding:4px 0;">PARA OBS / DISCORD</div>`;
    }

    const isOnlineOut = !b.isHw || !data.device || (data.is_online !== false && (hardwareDevices.sinks || []).some(s => s.name === data.device));
    const offlineBadgeOut = (!isOnlineOut && data.device) ? '<div class="strip-offline-badge" title="Dispositivo offline ou desconectado. Rotas em pausa para evitar realimentação.">⚠️ OFFLINE</div>' : '';

    const qualityBadgeHtml = b.isHw ? `
      <div class="strip-quality-badge" data-kind="output" data-strip="${b.id}" title="Configurar Qualidade de Áudio e Latência / Buffer">
        ${formatQualityBadge(data.quality)}
      </div>
    ` : '';

    strip.innerHTML = `
      <div class="strip-header">
        <span class="strip-title" style="color: ${b.color}" title="${b.label}">${b.label}</span>
        ${selectorHtml}
        ${offlineBadgeOut}
        ${qualityBadgeHtml}
      </div>

      <div class="strip-aux-controls" style="grid-template-columns: 1fr;">
        <button class="btn-mute ${data.mute ? 'active' : ''}" data-type="output" data-strip="${b.id}">MUTE</button>
      </div>

      <!-- Fader and VU Meter Area -->
      <div class="strip-fader-area">
        <div class="fader-scale-col">
          <span>+12</span>
          <span>+6</span>
          <span class="zero-db">0 dB</span>
          <span>-6</span>
          <span>-12</span>
          <span>-20</span>
          <span>-inf</span>
        </div>
        <div class="fader-track-col">
          <input type="range" class="fader-slider" data-type="output" data-strip="${b.id}" min="0" max="1.5" step="0.01" value="${data.volume}">
        </div>
        <div class="meter-canvas-col">
          <canvas class="vu-canvas" id="vu-${b.id}" width="12" height="110"></canvas>
        </div>
      </div>

      <div class="strip-readout">
        <span class="db-value" id="db-${b.id}">${volumeToDb(data.volume)}</span>
      </div>
    `;

    container.appendChild(strip);
  });
}

// Synchronize UI Controls with Backend State
function syncUiControls() {
  if (!mixerState) return;

  for (const [id, data] of Object.entries(mixerState.inputs || {})) {
    syncSingleStrip('input', id, data);
  }
  for (const [id, data] of Object.entries(mixerState.virtual_strips || {})) {
    syncSingleStrip('virtual', id, data);
  }
  for (const [id, data] of Object.entries(mixerState.outputs || {})) {
    const strip = document.getElementById(`strip-${id}`);
    if (strip) {
      const muteBtn = strip.querySelector('.btn-mute');
      if (muteBtn) muteBtn.classList.toggle('active', !!data.mute);
    }
  }
}

function syncSingleStrip(type, id, data) {
  const strip = document.getElementById(`strip-${id}`);
  if (!strip) return;

  if (data.routes) {
    for (const [bus, active] of Object.entries(data.routes)) {
      const btn = strip.querySelector(`.btn-route-${bus.toLowerCase()}`);
      if (btn) btn.classList.toggle('active', active);
    }
  }

  const muteBtn = strip.querySelector('.btn-mute');
  if (muteBtn) muteBtn.classList.toggle('active', !!data.mute);

  const soloBtn = strip.querySelector('.btn-solo');
  if (soloBtn) soloBtn.classList.toggle('active', !!data.solo);
}

// ==========================================================================
// Event Listeners & Interaction
// ==========================================================================

function setupEventListeners() {
  const deck = document.getElementById('mixerDeck');

  // Matrix Route Toggles
  deck.addEventListener('click', (e) => {
    const routeBtn = e.target.closest('.btn-route');
    if (routeBtn) {
      const stripType = routeBtn.dataset.type;
      const stripId = routeBtn.dataset.strip;
      const busId = routeBtn.dataset.bus;
      const willBeActive = !routeBtn.classList.contains('active');

      routeBtn.classList.toggle('active', willBeActive);

      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({
          action: 'set_route',
          strip_type: stripType,
          strip_id: stripId,
          bus_id: busId,
          enabled: willBeActive
        }));
      } else {
        fetch('/api/route', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            strip_type: stripType,
            strip_id: stripId,
            bus_id: busId,
            enabled: willBeActive
          })
        });
      }
      return;
    }

    // Mute Button
    const muteBtn = e.target.closest('.btn-mute');
    if (muteBtn) {
      const stripType = muteBtn.dataset.type;
      const stripId = muteBtn.dataset.strip;
      const willMute = !muteBtn.classList.contains('active');

      muteBtn.classList.toggle('active', willMute);

      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({
          action: 'set_mute',
          strip_type: stripType,
          strip_id: stripId,
          mute: willMute
        }));
      }
      return;
    }

    // DSP Button
    const dspBtn = e.target.closest('.strip-dsp-btn');
    if (dspBtn) {
      const stripId = dspBtn.dataset.strip;
      openDspModal(stripId);
      return;
    }

    // Quality Badge Click
    const qBadge = e.target.closest('.strip-quality-badge');
    if (qBadge) {
      const kind = qBadge.dataset.kind;
      const stripId = qBadge.dataset.strip;
      openQualityModal(kind, stripId);
      return;
    }

    // Network Strip Status / Config Click
    if (e.target.closest('#stripNetStatusBtn')) {
      openNetworkStreamModal();
      return;
    }

    // Network Strip Quick On/Off Toggle
    if (e.target.closest('#stripNetQuickToggle')) {
      toggleNetworkStream();
      return;
    }
  });

  // Fader Input
  deck.addEventListener('input', (e) => {
    const slider = e.target.closest('.fader-slider');
    if (slider) {
      const stripType = slider.dataset.type;
      const stripId = slider.dataset.strip;
      const val = parseFloat(slider.value);

      const dbEl = document.getElementById(`db-${stripId}`);
      if (dbEl) dbEl.textContent = volumeToDb(val);

      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({
          action: 'set_volume',
          strip_type: stripType,
          strip_id: stripId,
          volume: val
        }));
      }
    }
  });

  // Double Click on Fader to Reset to 0 dB
  deck.addEventListener('dblclick', (e) => {
    const slider = e.target.closest('.fader-slider');
    if (slider) {
      slider.value = 1.0;
      slider.dispatchEvent(new Event('input', { bubbles: true }));
      showToast('Fader redefinido para 0 dB');
    }
  });

  // Device Selector Changes
  deck.addEventListener('change', (e) => {
    const sel = e.target.closest('.strip-device-select');
    if (sel) {
      const kind = sel.dataset.kind;
      const targetId = sel.dataset.strip;
      const devName = sel.value;

      fetch('/api/device', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind, target_id: targetId, device_name: devName })
      })
      .then(res => res.json())
      .then(() => showToast(`Dispositivo alterado para ${targetId}`));
    }
  });

  // System Defaults Banner Listeners
  const btnSetAll = document.getElementById('btnSetAllVmDefault');
  if (btnSetAll) {
    btnSetAll.addEventListener('click', () => {
      fetch('/api/defaults/set_auralis', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ output: true, input: true })
      })
      .then(res => res.json())
      .then(data => {
        systemDefaults = data.defaults;
        renderSystemDefaults();
        showToast('⭐ Auralis ativado como Saída e Entrada padrão do Linux Mint!');
      });
    });
  }

  const btnQuickSink = document.getElementById('btnQuickSetVmSink');
  if (btnQuickSink) {
    btnQuickSink.addEventListener('click', () => {
      fetch('/api/defaults/set', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'sink', device: 'VM_System' })
      })
      .then(res => res.json())
      .then(data => {
        systemDefaults = data.defaults;
        renderSystemDefaults();
        showToast('Saída padrão definida para Auralis (Desktop)!');
      });
    });
  }

  const btnQuickSource = document.getElementById('btnQuickSetVmSource');
  if (btnQuickSource) {
    btnQuickSource.addEventListener('click', () => {
      fetch('/api/defaults/set', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'source', device: 'VM_Mic_Out' })
      })
      .then(res => res.json())
      .then(data => {
        systemDefaults = data.defaults;
        renderSystemDefaults();
        showToast('Microfone padrão definido para Auralis Virtual (B1)!');
      });
    });
  }

  const selSink = document.getElementById('selectDefaultSink');
  if (selSink) {
    selSink.addEventListener('change', (e) => {
      const dev = e.target.value;
      fetch('/api/defaults/set', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'sink', device: dev })
      })
      .then(res => res.json())
      .then(data => {
        systemDefaults = data.defaults;
        renderSystemDefaults();
        showToast('Saída padrão alterada no Linux Mint!');
      });
    });
  }

  const selSource = document.getElementById('selectDefaultSource');
  if (selSource) {
    selSource.addEventListener('change', (e) => {
      const dev = e.target.value;
      fetch('/api/defaults/set', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'source', device: dev })
      })
      .then(res => res.json())
      .then(data => {
        systemDefaults = data.defaults;
        renderSystemDefaults();
        showToast('Microfone padrão alterado no Linux Mint!');
      });
    });
  }

  // Quality Modal Listeners
  const btnOpenQuality = document.getElementById('btnOpenQualitySettings');
  if (btnOpenQuality) {
    btnOpenQuality.addEventListener('click', () => openQualityModal('output'));
  }

  const btnCloseQuality = document.getElementById('btnCloseQuality');
  if (btnCloseQuality) {
    btnCloseQuality.addEventListener('click', closeQualityModal);
  }

  const btnCancelQuality = document.getElementById('btnCancelQuality');
  if (btnCancelQuality) {
    btnCancelQuality.addEventListener('click', closeQualityModal);
  }

  const btnSaveQuality = document.getElementById('btnSaveQualityModal');
  if (btnSaveQuality) {
    btnSaveQuality.addEventListener('click', saveQualitySettings);
  }

  const qualityModalBackdrop = document.getElementById('qualityModal');
  if (qualityModalBackdrop) {
    qualityModalBackdrop.addEventListener('click', (e) => {
      if (e.target === qualityModalBackdrop) closeQualityModal();
    });
  }

  // Quality Tabs
  document.querySelectorAll('.quality-tab-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      switchQualityTab(btn.dataset.tab);
    });
  });

  // Presets
  document.querySelectorAll('.btn-apply-preset').forEach(btn => {
    btn.addEventListener('click', () => {
      applyPreset(btn.dataset.preset);
    });
  });

  // Top Bar Actions
  const btnOpenNet = document.getElementById('btnOpenNetworkStream');
  if (btnOpenNet) btnOpenNet.addEventListener('click', openNetworkStreamModal);
  const btnCloseNet = document.getElementById('btnCloseNetworkModal');
  if (btnCloseNet) btnCloseNet.addEventListener('click', closeNetworkStreamModal);
  const btnCancelNet = document.getElementById('btnCancelNetworkModal');
  if (btnCancelNet) btnCancelNet.addEventListener('click', closeNetworkStreamModal);
  const btnToggleNet = document.getElementById('btnToggleNetworkStream');
  if (btnToggleNet) btnToggleNet.addEventListener('click', toggleNetworkStream);
  const btnSaveNet = document.getElementById('btnSaveNetworkStream');
  if (btnSaveNet) btnSaveNet.addEventListener('click', saveNetworkStreamSettings);

  const netBackdrop = document.getElementById('networkStreamModal');
  if (netBackdrop) {
    netBackdrop.addEventListener('click', (e) => {
      if (e.target === netBackdrop) closeNetworkStreamModal();
    });
  }

  document.querySelectorAll('.btn-net-port-preset').forEach(btn => {
    btn.addEventListener('click', () => {
      const inp = document.getElementById('inpNetPort');
      if (inp) {
        inp.value = btn.dataset.port;
        const fwEl = document.getElementById('netFirewallCmd');
        if (fwEl) fwEl.textContent = `sudo ufw allow ${btn.dataset.port}/tcp`;
      }
    });
  });

  const inpNetPort = document.getElementById('inpNetPort');
  if (inpNetPort) {
    inpNetPort.addEventListener('input', () => {
      const p = parseInt(inpNetPort.value) || 4711;
      const fwEl = document.getElementById('netFirewallCmd');
      if (fwEl) fwEl.textContent = `sudo ufw allow ${p}/tcp`;
    });
  }

  const btnCopyIp = document.getElementById('btnCopyNetIp');
  if (btnCopyIp) {
    btnCopyIp.addEventListener('click', () => {
      const ip = (document.getElementById('netDisplayIp') || {}).textContent || '';
      copyToClipboard(ip, `IP ${ip} copiado!`);
    });
  }

  const btnCopyPort = document.getElementById('btnCopyNetPort');
  if (btnCopyPort) {
    btnCopyPort.addEventListener('click', () => {
      const port = (document.getElementById('netDisplayPort') || {}).textContent || '';
      copyToClipboard(port, `Porta ${port} copiada!`);
    });
  }

  const btnCopyFw = document.getElementById('btnCopyFwCmd');
  if (btnCopyFw) {
    btnCopyFw.addEventListener('click', () => {
      const cmd = (document.getElementById('netFirewallCmd') || {}).textContent || '';
      copyToClipboard(cmd, 'Comando de firewall copiado!');
    });
  }

  document.getElementById('btnOpenAppRouter').addEventListener('click', openAppRouterModal);
  document.getElementById('btnCloseAppRouter').addEventListener('click', closeAppRouterModal);
  document.getElementById('btnDoneAppRouter').addEventListener('click', closeAppRouterModal);
  document.getElementById('btnRefreshApps').addEventListener('click', refreshApps);
  const btnRefInline = document.getElementById('btnRefreshAppsInline');
  if (btnRefInline) btnRefInline.addEventListener('click', refreshApps);

  // Refresh Devices Button (Hardware Scan without interrupting audio)
  const btnRefreshDevices = document.getElementById('btnRefreshDevices');
  if (btnRefreshDevices) {
    btnRefreshDevices.addEventListener('click', async () => {
      const icon = btnRefreshDevices.querySelector('.btn-icon');
      if (icon) icon.classList.add('spin-animation');
      try {
        const res = await fetch('/api/devices/refresh', { method: 'POST' });
        const data = await res.json();
        if (data.success && data.hardware) {
          hardwareDevices = data.hardware;
          if (data.system_defaults) {
            systemDefaults = data.system_defaults;
          }
          updateAllDeviceDropdowns(data.hardware);
          const numSinks = (data.hardware.sinks || []).length;
          const numSources = (data.hardware.sources || []).length;
          showToast(`Dispositivos atualizados! (${numSinks} saídas, ${numSources} entradas detectadas)`);
        } else {
          showToast('Erro ao atualizar dispositivos de áudio');
        }
      } catch (err) {
        console.error('Error refreshing devices:', err);
        showToast('Falha na comunicação com o servidor');
      } finally {
        if (icon) icon.classList.remove('spin-animation');
      }
    });
  }

  // Soft Restart Audio Button (Zero Pops / Zero Burst Noise)
  const btnRestartAudio = document.getElementById('btnRestartAudio');
  if (btnRestartAudio) {
    btnRestartAudio.addEventListener('click', async () => {
      const icon = btnRestartAudio.querySelector('.btn-icon');
      if (icon) icon.classList.add('spin-animation');
      showToast('Reiniciando conexões de áudio suavemente...');
      try {
        const res = await fetch('/api/reset', { method: 'POST' });
        const data = await res.json();
        if (data.success) {
          if (data.state && data.state.state) {
            mixerState = data.state.state;
          }
          if (data.state && data.state.hardware) {
            hardwareDevices = data.state.hardware;
            updateAllDeviceDropdowns(data.state.hardware);
          }
          syncUiControls();
          showToast('Áudio reiniciado suavemente (sem ruídos ou estalos)!');
        } else {
          showToast('Erro ao reiniciar rotas de áudio');
        }
      } catch (err) {
        console.error('Error resetting audio:', err);
        showToast('Erro ao conectar com o servidor');
      } finally {
        if (icon) icon.classList.remove('spin-animation');
      }
    });
  }

  document.getElementById('btnSaveConfig').addEventListener('click', () => {
    fetch('/api/save', { method: 'POST' })
      .then(res => res.json())
      .then(() => showToast('Configurações salvas permanentemente!'));
  });

  const btnResetAndExit = document.getElementById('btnResetAndExit');
  if (btnResetAndExit) {
    btnResetAndExit.addEventListener('click', async () => {
      const confirmed = confirm(
        "⚠️ ATENÇÃO: Reset Geral e Encerramento\n\n" +
        "Deseja realmente remover TODAS as configurações e dispositivos virtuais do Auralis?\n\n" +
        "• Todos os canais virtuais (VM_System, VM_Game, etc.) serão descarregados\n" +
        "• O áudio do seu computador será restaurado para seus alto-falantes/fones físicos\n" +
        "• O Auralis será fechado completamente\n\n" +
        "Deseja continuar?"
      );
      if (!confirmed) return;

      showToast('Removendo configurações e restaurando áudio do sistema...');
      try {
        const res = await fetch('/api/reset_and_exit', { method: 'POST' });
        const data = await res.json();
        if (data.success) {
          const overlay = document.createElement('div');
          overlay.style.position = 'fixed';
          overlay.style.top = '0';
          overlay.style.left = '0';
          overlay.style.width = '100vw';
          overlay.style.height = '100vh';
          overlay.style.background = 'rgba(10, 15, 23, 0.96)';
          overlay.style.zIndex = '99999';
          overlay.style.display = 'flex';
          overlay.style.flexDirection = 'column';
          overlay.style.alignItems = 'center';
          overlay.style.justifyContent = 'center';
          overlay.style.color = '#ffffff';
          overlay.style.fontFamily = 'Inter, sans-serif';
          overlay.innerHTML = '<div style="text-align: center; max-width: 520px; padding: 36px; background: #16202e; border: 1px solid #2a3b50; border-radius: 14px; box-shadow: 0 16px 50px rgba(0,0,0,0.6);">' +
            '<div style="font-size: 56px; margin-bottom: 16px;">🧹</div>' +
            '<h2 style="font-size: 22px; font-weight: 700; margin-bottom: 12px; color: #38bdf8;">Configurações Removidas</h2>' +
            '<p style="font-size: 14px; line-height: 1.6; color: #94a3b8; margin-bottom: 18px;">Todos os canais virtuais do Auralis foram descarregados com sucesso. O áudio do sistema foi restaurado diretamente para os seus dispositivos físicos originais.</p>' +
            '<p style="font-size: 13px; color: #64748b; margin-bottom: 24px;">O Auralis foi encerrado com sucesso.</p>' +
            '<button onclick="window.close()" style="background: #2563eb; color: white; border: none; padding: 10px 24px; border-radius: 6px; font-weight: 600; cursor: pointer; font-size: 14px;">Fechar Esta Aba</button>' +
            '</div>';
          document.body.appendChild(overlay);
        } else {
          showToast('Erro ao remover configurações: ' + (data.error || 'Falha'));
        }
      } catch (err) {
        showToast('O Auralis foi encerrado com sucesso!');
      }
    });
  }

  // DSP Modal Events
  document.getElementById('btnCloseDsp').addEventListener('click', closeDspModal);
  document.getElementById('btnDoneDsp').addEventListener('click', closeDspModal);

  document.getElementById('dspGateSlider').addEventListener('input', (e) => {
    const val = parseInt(e.target.value);
    document.getElementById('dspGateVal').textContent = `${val} dB`;
    saveDspParam('gate', val);
  });

  document.getElementById('dspGateToggle').addEventListener('change', (e) => {
    saveDspParam('gate_enabled', e.target.checked);
  });

  ['Low', 'Mid', 'High'].forEach(band => {
    const slider = document.getElementById(`eq${band}Slider`);
    slider.addEventListener('input', (e) => {
      const val = parseFloat(e.target.value);
      document.getElementById(`eq${band}Val`).textContent = `${val > 0 ? '+' : ''}${val} dB`;
      saveDspParam(`eq_${band.toLowerCase()}`, val);
    });
  });

  document.getElementById('btnResetEq').addEventListener('click', () => {
    ['Low', 'Mid', 'High'].forEach(band => {
      const slider = document.getElementById(`eq${band}Slider`);
      slider.value = 0;
      document.getElementById(`eq${band}Val`).textContent = '0 dB';
      saveDspParam(`eq_${band.toLowerCase()}`, 0);
    });
  });
}

function saveDspParam(key, value) {
  fetch('/api/dsp', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ strip_id: activeDspStripId, key, value })
  });
}

// ==========================================================================
// Canvas VU-Meter Animation Loop (60 FPS)
// ==========================================================================

function startVuAnimationLoop() {
  function renderFrame() {
    const canvases = document.querySelectorAll('.vu-canvas');
    canvases.forEach(canvas => {
      const id = canvas.id.replace('vu-', '');
      const rawTarget = peakToVuFraction(peakMeters[id] || 0.0);
      const prev = displayedPeaks[id] || 0.0;
      // Instant rise on peaks, smooth natural decay
      const current = (rawTarget >= prev) ? rawTarget : Math.max(0, prev * 0.88 - 0.002);
      displayedPeaks[id] = current;

      const rawHold = peakHold[id] ? peakHold[id].value : 0.0;
      const hold = peakToVuFraction(rawHold);
      drawVuMeter(canvas, current, hold);
    });
    requestAnimationFrame(renderFrame);
  }
  requestAnimationFrame(renderFrame);
}

function drawVuMeter(canvas, level, holdLevel) {
  const ch = Math.max(80, canvas.clientHeight || (canvas.parentElement ? canvas.parentElement.clientHeight : 180));
  const cw = Math.max(10, canvas.clientWidth || 14);
  if (canvas.height !== ch || canvas.width !== cw) {
    canvas.height = ch;
    canvas.width = cw;
  }
  const ctx = canvas.getContext('2d');
  const w = canvas.width;
  const h = canvas.height;

  ctx.fillStyle = '#03060a';
  ctx.fillRect(0, 0, w, h);

  const totalSegments = Math.max(18, Math.floor(h / 7));
  const segmentGap = 2;
  const segHeight = Math.max(2, (h - (totalSegments - 1) * segmentGap) / totalSegments);
  const activeSegments = Math.round(Math.min(1.0, level) * totalSegments);
  const holdSegment = Math.round(Math.min(1.0, holdLevel) * totalSegments);

  for (let i = 0; i < totalSegments; i++) {
    const segIndexFromBottom = i;
    const y = h - (i + 1) * segHeight - i * segmentGap;

    let activeColor = '#00e676';
    let dimColor = '#062916';

    if (segIndexFromBottom > totalSegments * 0.85) {
      activeColor = '#ff2a5f';
      dimColor = '#2d0610';
    } else if (segIndexFromBottom > totalSegments * 0.65) {
      activeColor = '#ff9100';
      dimColor = '#2d1804';
    }

    if (i < activeSegments) {
      ctx.fillStyle = activeColor;
      ctx.shadowColor = activeColor;
      ctx.shadowBlur = 6;
      ctx.fillRect(1, y, w - 2, segHeight);
      ctx.shadowBlur = 0;
    } else if (i === holdSegment && holdLevel > 0.05) {
      ctx.fillStyle = activeColor;
      ctx.fillRect(1, y, w - 2, segHeight);
    } else {
      ctx.fillStyle = dimColor;
      ctx.fillRect(1, y, w - 2, segHeight);
    }
  }
}

function openAppRouterModal() {
  refreshApps();
  document.getElementById('appRouterModal').classList.remove('hidden');
}

function closeAppRouterModal() {
  document.getElementById('appRouterModal').classList.add('hidden');
}

function updateActiveAppsCount() {
  const badge = document.getElementById('activeAppsCount');
  if (badge) {
    const count = (liveApps && liveApps.length) || 0;
    badge.textContent = count;
    badge.style.display = count > 0 ? 'inline-flex' : 'none';
  }
}

function refreshApps() {
  fetch('/api/apps')
    .then(res => res.json())
    .then(data => {
      liveApps = data.apps || [];
      updateActiveAppsCount();
      renderAppRouterList();
    });
}

function renderAppRouterList() {
  const targets = [
    document.getElementById('inlineAppRouterList'),
    document.getElementById('appRouterList')
  ].filter(Boolean);

  if (targets.length === 0) return;

  if (!liveApps || liveApps.length === 0) {
    const emptyHtml = `
      <div class="empty-apps-state">
        <span class="empty-icon">🎧</span>
        <div class="empty-text">Nenhum aplicativo reproduzindo áudio no momento.</div>
        <div class="empty-sub">Abra o YouTube, Spotify, Discord ou jogos para gerenciá-los aqui!</div>
      </div>
    `;
    targets.forEach(t => t.innerHTML = emptyHtml);
    return;
  }

  targets.forEach(target => {
    target.innerHTML = '';
    const isInline = target.id === 'inlineAppRouterList';

    liveApps.forEach(app => {
      const card = document.createElement('div');
      card.className = isInline ? 'app-item-card app-item-compact' : 'app-item-card';

      const pillButtons = [
        { id: 'system', label: 'Desk' },
        { id: 'game', label: 'Jogo' },
        { id: 'voice', label: 'Voz' },
        { id: 'music', label: 'Mús' },
        { id: 'aux', label: 'Aux' }
      ].map(p => `
        <button class="app-pill-btn ${app.current_strip === p.id ? 'active' : ''}" 
                data-appid="${app.id}" data-stripid="${p.id}" title="Mover ${app.name} para [${p.id.toUpperCase()}]">
          ${p.label}
        </button>
      `).join('');

      card.innerHTML = `
        <div class="app-info-group">
          <div class="app-icon">🎵</div>
          <div>
            <div class="app-name">${app.name}</div>
            <div class="app-media-title" title="${app.title}">${app.title || 'Áudio ativo'}</div>
          </div>
        </div>
        <div class="app-pills-row">
          ${pillButtons}
        </div>
      `;

      card.querySelectorAll('.app-pill-btn').forEach(btn => {
        btn.addEventListener('click', () => {
          const appId = btn.dataset.appid;
          const stripId = btn.dataset.stripid;
          
          fetch('/api/app/move', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ app_id: appId, strip_id: stripId })
          })
          .then(res => res.json())
          .then(result => {
            if (result.success) {
              app.current_strip = stripId;
              renderAppRouterList();
              showToast(`Áudio de "${app.name}" movido para [${stripId.toUpperCase()}] e salvo!`);
            }
          });
        });
      });

      target.appendChild(card);
    });
  });
}

// ==========================================================================
// DSP Modal
// ==========================================================================

function openDspModal(stripId) {
  activeDspStripId = stripId;
  const stripData = mixerState.inputs[stripId];
  if (!stripData) return;

  const dsp = stripData.dsp || {};
  document.getElementById('dspModalTitle').textContent = `🎚️ Efeitos e DSP - ${stripData.label || stripId.toUpperCase()}`;
  document.getElementById('dspGateToggle').checked = !!dsp.gate_enabled;
  document.getElementById('dspGateSlider').value = dsp.gate || -45;
  document.getElementById('dspGateVal').textContent = `${dsp.gate || -45} dB`;

  document.getElementById('eqLowSlider').value = dsp.eq_low || 0;
  document.getElementById('eqLowVal').textContent = `${(dsp.eq_low || 0) > 0 ? '+' : ''}${dsp.eq_low || 0} dB`;

  document.getElementById('eqMidSlider').value = dsp.eq_mid || 0;
  document.getElementById('eqMidVal').textContent = `${(dsp.eq_mid || 0) > 0 ? '+' : ''}${dsp.eq_mid || 0} dB`;

  document.getElementById('eqHighSlider').value = dsp.eq_high || 0;
  document.getElementById('eqHighVal').textContent = `${(dsp.eq_high || 0) > 0 ? '+' : ''}${dsp.eq_high || 0} dB`;

  document.getElementById('dspModal').classList.remove('hidden');
}

function closeDspModal() {
  document.getElementById('dspModal').classList.add('hidden');
}

// ==========================================================================
// Toast Notification System
// ==========================================================================

function showToast(message) {
  const container = document.getElementById('toastContainer');
  if (!container) return;
  const toast = document.createElement('div');
  toast.className = 'toast';
  toast.textContent = message;
  container.appendChild(toast);

  setTimeout(() => {
    toast.style.opacity = '0';
    toast.style.transform = 'translateY(10px)';
    toast.style.transition = 'all 0.25s ease';
    setTimeout(() => toast.remove(), 250);
  }, 2500);
}


// ==========================================================================
// Audio Quality & Buffer Management Functions
// ==========================================================================

function formatQualityBadge(quality) {
  const q = quality || {};
  const lat = q.latency_msec || 40;
  const rate = q.sample_rate && q.sample_rate > 0 ? `${Math.round(q.sample_rate / 1000)}k` : 'Auto';
  const qPreset = (q.resample_quality >= 10) ? 'Hi-Fi' : ((q.resample_quality <= 4) ? 'Std' : 'HQ');
  return `⚡ ${lat}ms · ${rate} · ${qPreset}`;
}

function updateStripQualityBadges() {
  document.querySelectorAll('.strip-quality-badge').forEach(badge => {
    const kind = badge.dataset.kind;
    const stripId = badge.dataset.strip;
    let q = null;
    if (kind === 'output' && mixerState && mixerState.outputs && mixerState.outputs[stripId]) {
      q = mixerState.outputs[stripId].quality;
    } else if (kind === 'input' && mixerState && mixerState.inputs && mixerState.inputs[stripId]) {
      q = mixerState.inputs[stripId].quality;
    }
    badge.innerHTML = formatQualityBadge(q);
  });
}

function openQualityModal(preferredKind, targetStripId) {
  const modal = document.getElementById('qualityModal');
  if (!modal) return;

  fetch('/api/quality')
    .then(r => r.json())
    .then(data => {
      if (data.success) {
        if (mixerState) {
          mixerState.global_quality = data.global_quality;
          for (const [k, v] of Object.entries(data.outputs || {})) {
            if (mixerState.outputs && mixerState.outputs[k]) mixerState.outputs[k].quality = v;
          }
          for (const [k, v] of Object.entries(data.inputs || {})) {
            if (mixerState.inputs && mixerState.inputs[k]) mixerState.inputs[k].quality = v;
          }
        }
        if (data.hardware) {
          hardwareDevices = data.hardware;
        }
      }
      renderQualityModalContent();
      
      let tabName = 'tabQualityOutputs';
      if (preferredKind === 'input') {
        tabName = 'tabQualityInputs';
      } else if (preferredKind === 'presets') {
        tabName = 'tabQualityPresets';
      } else if (preferredKind === 'global') {
        tabName = 'tabQualityGlobal';
      }
      switchQualityTab(tabName);

      modal.classList.remove('hidden');

      if (targetStripId) {
        setTimeout(() => {
          const card = document.getElementById(`quality-card-${preferredKind}-${targetStripId}`);
          if (card) {
            card.scrollIntoView({ behavior: 'smooth', block: 'center' });
            card.style.borderColor = 'var(--accent-cyan)';
            card.style.boxShadow = '0 0 16px rgba(0, 240, 255, 0.4)';
            setTimeout(() => {
              card.style.borderColor = '';
              card.style.boxShadow = '';
            }, 1800);
          }
        }, 100);
      }
    })
    .catch(err => {
      console.error('Error opening quality modal:', err);
      renderQualityModalContent();
      modal.classList.remove('hidden');
    });
}

function closeQualityModal() {
  const modal = document.getElementById('qualityModal');
  if (modal) modal.classList.add('hidden');
}

function switchQualityTab(tabId) {
  document.querySelectorAll('.quality-tab-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === tabId);
  });
  document.querySelectorAll('.quality-tab-content').forEach(content => {
    content.classList.toggle('active', content.id === tabId);
  });
}

function renderQualityModalContent() {
  renderQualityOutputs();
  renderQualityInputs();
  renderQualityGlobal();
}

function renderQualityOutputs() {
  const container = document.getElementById('qualityOutputsContainer');
  if (!container || !mixerState || !mixerState.outputs) return;
  container.innerHTML = '';

  const buses = [
    { id: 'A1', label: 'A1 - FONE WIRELESS 1', badgeClass: 'bus-badge-a1' },
    { id: 'A2', label: 'A2 - FONE WIRELESS 2', badgeClass: 'bus-badge-a2' },
    { id: 'A3', label: 'A3 - FONE SAÍDA P2 (PLACA MÃE)', badgeClass: 'bus-badge-a3' },
    { id: 'A4', label: 'A4 - FONE BLUETOOTH / AUX', badgeClass: 'bus-badge-a4' }
  ];

  buses.forEach(b => {
    const data = mixerState.outputs[b.id];
    if (!data) return;

    const hwSink = (hardwareDevices.sinks || []).find(s => s.name === data.device);
    const card = buildQualityCardHtml('output', b.id, b.label, b.badgeClass, data, hwSink);
    container.appendChild(card);
  });
}

function renderQualityInputs() {
  const container = document.getElementById('qualityInputsContainer');
  if (!container || !mixerState || !mixerState.inputs) return;
  container.innerHTML = '';

  const inputs = [
    { id: 'mic1', label: 'MICROFONE 1', badgeClass: 'bus-badge-mic' },
    { id: 'mic2', label: 'MICROFONE 2', badgeClass: 'bus-badge-mic' },
    { id: 'mic3', label: 'MICROFONE 3', badgeClass: 'bus-badge-mic' },
    { id: 'mic4', label: 'ENTRADA 4 / SISTEMA', badgeClass: 'bus-badge-mic' }
  ];

  inputs.forEach(item => {
    const data = mixerState.inputs[item.id];
    if (!data) return;

    const hwSource = (hardwareDevices.sources || []).find(s => s.name === data.device);
    const card = buildQualityCardHtml('input', item.id, item.label, item.badgeClass, data, hwSource);
    container.appendChild(card);
  });
}

function buildQualityCardHtml(kind, id, title, badgeClass, stripData, hwDev) {
  const card = document.createElement('div');
  card.className = 'quality-device-card';
  card.id = `quality-card-${kind}-${id}`;

  const q = stripData.quality || { latency_msec: 40, sample_rate: 0, resample_quality: 4 };
  const lat = q.latency_msec || 40;
  const devDesc = hwDev ? hwDev.desc : (stripData.device ? stripData.device : 'Nenhum dispositivo selecionado');
  const isBt = hwDev && hwDev.is_bluetooth;
  const isOnline = !stripData.device || ((stripData.is_online !== false) && !!hwDev);

  let offlineWarningHtml = '';
  if (stripData.device && !isOnline) {
    offlineWarningHtml = `
      <div class="quality-offline-banner">
        ⚠️ <strong>Dispositivo Desconectado ou Desligado</strong><br>
        O áudio para este canal foi colocado em pausa automaticamente pelo sistema para evitar estouro de buffer e ruídos. Ligue o dispositivo ou selecione outro para reativar.
      </div>
    `;
  }

  // Real Supported Hardware Rates Detection
  const supportedRates = (hwDev && hwDev.supported_rates && hwDev.supported_rates.length > 0) ? hwDev.supported_rates : [48000];
  const standardRates = [44100, 48000, 96000, 192000];
  const allRates = Array.from(new Set([...supportedRates, ...standardRates])).sort((a, b) => a - b);

  let rateOptionsHtml = `<option value="0" ${(!q.sample_rate || q.sample_rate === 0) ? 'selected' : ''}>Automático (Taxa Nativa Recomendada)</option>`;
  allRates.forEach(r => {
    const isNative = supportedRates.includes(r);
    const sel = (q.sample_rate === r) ? 'selected' : '';
    const label = `${(r / 1000).toFixed(1)} kHz ${isNative ? '• Nativo do Hardware ⭐' : '• Requer Reamostragem Sinc'}`;
    rateOptionsHtml += `<option value="${r}" ${sel}>${label}</option>`;
  });

  const supportedText = supportedRates.map(r => `${(r / 1000).toFixed(1)} kHz`).join(', ');

  let btSectionHtml = '';
  if (isBt && hwDev.bluetooth_codecs && hwDev.bluetooth_codecs.length > 0) {
    let codecOpts = '';
    hwDev.bluetooth_codecs.forEach(c => {
      const sel = (c.name === hwDev.active_profile) ? 'selected' : '';
      codecOpts += `<option value="${c.name}" ${sel}>${c.description} (${c.codec.toUpperCase()})</option>`;
    });

    btSectionHtml = `
      <div class="quality-control-row bt-codec-row">
        <label class="quality-label">
          <span>🎧 Codec Bluetooth de Alta Resolução</span>
          <span class="bt-chip">A2DP / HFP</span>
        </label>
        <select class="quality-bt-codec-select" data-card="${hwDev.card_name}">
          ${codecOpts}
        </select>
        <div class="quality-help-text">Altera o perfil do fone Bluetooth no PipeWire imediatamente.</div>
      </div>
    `;
  }

  card.innerHTML = `
    <div class="quality-card-header">
      <div class="quality-card-title-group">
        <span class="bus-badge ${badgeClass}">${id.toUpperCase()}</span>
        <span class="quality-card-title">${stripData.label || title}</span>
      </div>
      <div class="quality-device-sub" title="${devDesc}">${devDesc}</div>
    </div>

    <div class="quality-card-body">
      ${offlineWarningHtml}

      <!-- Latency / Buffer Size -->
      <div class="quality-control-row">
        <div class="quality-slider-header">
          <label class="quality-label">Latência do Cabo / Buffer do Loopback</label>
          <span class="quality-val-badge" id="val-badge-${kind}-${id}">${lat} ms</span>
        </div>
        <input type="range" class="quality-range-slider" 
               data-kind="${kind}" data-strip="${id}" 
               min="10" max="150" step="5" value="${lat}">
        <div class="quality-quick-latencies">
          <button type="button" class="btn-quick-lat" data-kind="${kind}" data-strip="${id}" data-val="15">15ms (Ultra)</button>
          <button type="button" class="btn-quick-lat" data-kind="${kind}" data-strip="${id}" data-val="25">25ms (Baixa)</button>
          <button type="button" class="btn-quick-lat" data-kind="${kind}" data-strip="${id}" data-val="40">40ms (Padrão)</button>
          <button type="button" class="btn-quick-lat" data-kind="${kind}" data-strip="${id}" data-val="60">60ms (Seguro)</button>
          <button type="button" class="btn-quick-lat" data-kind="${kind}" data-strip="${id}" data-val="100">100ms (HiFi)</button>
        </div>
      </div>

      <!-- Sample Rate -->
      <div class="quality-control-row">
        <label class="quality-label">Taxa de Amostragem (Sample Rate)</label>
        <select class="quality-select-field" data-field="sample_rate" data-kind="${kind}" data-strip="${id}">
          ${rateOptionsHtml}
        </select>
        <div class="quality-help-text">Frequências nativas suportadas pelo chip físico: <strong>${supportedText}</strong></div>
      </div>

      <!-- Resampling Quality -->
      <div class="quality-control-row">
        <label class="quality-label">Qualidade de Resampling (Filtro Sinc PipeWire)</label>
        <select class="quality-select-field" data-field="resample_quality" data-kind="${kind}" data-strip="${id}">
          <option value="4" ${(q.resample_quality === 4 || !q.resample_quality) ? 'selected' : ''}>Nível 4 (Padrão - Baixa Carga de CPU)</option>
          <option value="7" ${q.resample_quality === 7 ? 'selected' : ''}>Nível 7 (Alta Fidelidade)</option>
          <option value="10" ${q.resample_quality === 10 ? 'selected' : ''}>Nível 10 (Qualidade Estúdio / Audiófilo)</option>
          <option value="14" ${q.resample_quality === 14 ? 'selected' : ''}>Nível 14 (Precisão Matemática Máxima)</option>
        </select>
      </div>

      ${btSectionHtml}
    </div>
  `;

  // Slider input
  const slider = card.querySelector('.quality-range-slider');
  const badge = card.querySelector(`#val-badge-${kind}-${id}`);
  slider.addEventListener('input', (e) => {
    badge.textContent = `${e.target.value} ms`;
  });

  // Quick buttons
  card.querySelectorAll('.btn-quick-lat').forEach(btn => {
    btn.addEventListener('click', () => {
      const v = btn.dataset.val;
      slider.value = v;
      badge.textContent = `${v} ms`;
    });
  });

  // Bluetooth Codec change
  const btSelect = card.querySelector('.quality-bt-codec-select');
  if (btSelect) {
    btSelect.addEventListener('change', (e) => {
      const cardName = btSelect.dataset.card;
      const profileName = e.target.value;
      fetch('/api/quality/card_profile', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ card_name: cardName, profile_name: profileName })
      })
      .then(r => r.json())
      .then(res => {
        if (res.success) {
          showToast(`Codec Bluetooth atualizado para ${profileName}`);
        } else {
          showToast(`Erro ao alterar codec Bluetooth: ${res.error || 'Falha'}`);
        }
      });
    });
  }

  return card;
}

function renderQualityGlobal() {
  const gq = (mixerState && mixerState.global_quality) || {
    sample_rate: 48000,
    resample_quality: 7,
    quantum: 256,
    min_quantum: 128,
    routing_mode: 'direct',
    preset: 'balanced'
  };

  const selRate = document.getElementById('selGlobalRate');
  if (selRate) selRate.value = String(gq.sample_rate || 48000);

  const selRouting = document.getElementById('selGlobalRoutingMode');
  if (selRouting) selRouting.value = gq.routing_mode || 'direct';

  const selQ = document.getElementById('selGlobalQuantum');
  if (selQ) selQ.value = String(gq.quantum || 256);

  const selQuantum = document.getElementById('selGlobalMinQuantum');
  if (selQuantum) selQuantum.value = String(gq.min_quantum || 128);

  const selResample = document.getElementById('selGlobalResample');
  if (selResample) selResample.value = String(gq.resample_quality || 7);

  highlightActivePreset(gq.preset || 'balanced');
  updateFooterLatencyInfo();
}

function updateFooterLatencyInfo() {
  const gq = (mixerState && mixerState.global_quality) || {};
  const rate = gq.sample_rate || 48000;
  const quantum = gq.quantum || 256;
  const routingMode = gq.routing_mode || 'direct';
  const baseMs = ((quantum / rate) * 1000).toFixed(1);

  const bufChip = document.getElementById('footerBufferChip');
  if (bufChip) {
    bufChip.textContent = `Buffer: ${rate}Hz / ${quantum} smp • ${routingMode === 'direct' ? 'Direct' : 'Loopback'}`;
  }
  const latChip = document.getElementById('footerLatencyChip');
  if (latChip) {
    latChip.textContent = routingMode === 'direct'
      ? `Latência Base: ~${baseMs} ms (0 ms rota)`
      : `Latência Base: ~${baseMs} ms + Loopback`;
  }
}

function highlightActivePreset(presetName) {
  document.querySelectorAll('.preset-card').forEach(card => {
    card.classList.toggle('active-preset', card.dataset.preset === presetName);
  });
}

function applyPreset(presetName) {
  showToast(`Aplicando preset ${presetName}...`);
  fetch('/api/quality/global', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ preset: presetName })
  })
  .then(r => r.json())
  .then(data => {
    if (data.success) {
      if (mixerState) {
        mixerState.global_quality = data.global_quality;
      }
      fetch('/api/quality')
        .then(r => r.json())
        .then(qData => {
          if (qData.success) {
            mixerState.global_quality = qData.global_quality;
            for (const [k, v] of Object.entries(qData.outputs || {})) {
              if (mixerState.outputs && mixerState.outputs[k]) mixerState.outputs[k].quality = v;
            }
            for (const [k, v] of Object.entries(qData.inputs || {})) {
              if (mixerState.inputs && mixerState.inputs[k]) mixerState.inputs[k].quality = v;
            }
            renderQualityModalContent();
            updateStripQualityBadges();
          }
        });
      highlightActivePreset(presetName);
      showToast(`⚡ Preset "${presetName.toUpperCase()}" ativado em todos os canais!`);
    } else {
      showToast('Erro ao aplicar preset');
    }
  })
  .catch(err => {
    console.error('Error applying preset:', err);
    showToast('Falha na comunicação com o servidor');
  });
}

async function saveQualitySettings() {
  const statusEl = document.getElementById('qualityFooterStatus');
  if (statusEl) statusEl.textContent = 'Aplicando configurações de áudio no PipeWire...';

  try {
    const selRate = document.getElementById('selGlobalRate');
    const selRouting = document.getElementById('selGlobalRoutingMode');
    const selQ = document.getElementById('selGlobalQuantum');
    const selQuantum = document.getElementById('selGlobalMinQuantum');
    const selResample = document.getElementById('selGlobalResample');

    if (selRate && selQuantum && selResample) {
      await fetch('/api/quality/global', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          sample_rate: parseInt(selRate.value),
          routing_mode: selRouting ? selRouting.value : 'direct',
          quantum: selQ ? parseInt(selQ.value) : 256,
          min_quantum: parseInt(selQuantum.value),
          resample_quality: parseInt(selResample.value)
        })
      });
    }

    const cardPromises = [];
    document.querySelectorAll('.quality-device-card').forEach(card => {
      const slider = card.querySelector('.quality-range-slider');
      if (!slider) return;
      const kind = slider.dataset.kind;
      const stripId = slider.dataset.strip;
      const lat = parseInt(slider.value);

      const rateSel = card.querySelector('.quality-select-field[data-field="sample_rate"]');
      const resampleSel = card.querySelector('.quality-select-field[data-field="resample_quality"]');

      const sampleRate = rateSel ? parseInt(rateSel.value) : 0;
      const resampleQ = resampleSel ? parseInt(resampleSel.value) : 4;

      const p = fetch('/api/quality/device', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          kind: kind,
          target_id: stripId,
          quality: {
            latency_msec: lat,
            sample_rate: sampleRate,
            resample_quality: resampleQ
          }
        })
      }).then(r => r.json()).then(res => {
        if (res.success && mixerState) {
          if (kind === 'output' && mixerState.outputs && mixerState.outputs[stripId]) {
            mixerState.outputs[stripId].quality = res.quality;
          } else if (kind === 'input' && mixerState.inputs && mixerState.inputs[stripId]) {
            mixerState.inputs[stripId].quality = res.quality;
          }
        }
      });
      cardPromises.push(p);
    });

    await Promise.all(cardPromises);
    updateStripQualityBadges();
    if (statusEl) statusEl.textContent = 'Configurações sincronizadas com PipeWire Core';
    showToast('💾 Qualidade e buffers salvos e aplicados suavemente!');
  } catch (err) {
    console.error('Error saving quality settings:', err);
    if (statusEl) statusEl.textContent = 'Erro ao salvar configurações';
    showToast('Erro ao salvar algumas configurações de qualidade');
  }
}

// ==========================================================================
// LAN Audio Streaming (Simple Protocol Player) Functions
// ==========================================================================

function copyToClipboard(text, successMsg) {
  if (!text) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text)
      .then(() => showToast(successMsg || 'Copiado!'))
      .catch(() => showToast('Não foi possível copiar automaticamente'));
  } else {
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      showToast(successMsg || 'Copiado!');
    } catch (e) {
      showToast('Não foi possível copiar automaticamente');
    }
    document.body.removeChild(ta);
  }
}

function updateNetworkStreamUi() {
  const ns = networkStream || {
    enabled: false,
    port: 4711,
    rate: 48000,
    channels: 2,
    source_mode: 'bus_net',
    auto_start: false,
    primary_ip: '127.0.0.1',
    clients: [],
    client_count: 0,
    error: ''
  };

  const isOn = !!ns.enabled;
  const port = ns.port || 4711;
  const rate = ns.rate || 48000;
  const channels = ns.channels || 2;
  const clientCount = ns.client_count || 0;

  // 1. Header Button Badge
  const headerBtn = document.getElementById('btnOpenNetworkStream');
  const headerBadge = document.getElementById('headerNetBadge');
  if (headerBtn) headerBtn.classList.toggle('active', isOn);
  if (headerBadge) {
    headerBadge.classList.toggle('active', isOn);
    headerBadge.textContent = isOn ? (clientCount > 0 ? `ON • ${clientCount}` : 'ON') : 'OFF';
  }

  // 2. Master NET Strip Controls
  const stripBadge = document.getElementById('stripNetStatusBtn');
  if (stripBadge) {
    stripBadge.classList.toggle('active', isOn);
    stripBadge.textContent = isOn
      ? `● AO VIVO :${port}${clientCount > 0 ? ` (${clientCount})` : ''}`
      : '○ REDE OFF • CONFIG';
  }
  const stripToggle = document.getElementById('stripNetQuickToggle');
  if (stripToggle) {
    stripToggle.classList.toggle('active', isOn);
    stripToggle.textContent = isOn ? '⏹ PARAR STREAM' : '▶ LIGAR STREAM';
  }

  // 3. Modal Content
  const heroCard = document.getElementById('netHeroCard');
  const heroStatus = document.getElementById('netHeroStatus');
  const heroSub = document.getElementById('netHeroSub');
  const toggleBtn = document.getElementById('btnToggleNetworkStream');
  const errBanner = document.getElementById('netErrorBanner');

  if (heroCard) heroCard.classList.toggle('active', isOn);
  if (heroStatus) {
    heroStatus.textContent = isOn
      ? `TRANSMITINDO NA REDE LOCAL (${ns.primary_ip}:${port})`
      : 'TRANSMISSÃO DESATIVADA';
  }
  if (heroSub) {
    heroSub.textContent = isOn
      ? `Fonte ativa: ${ns.source_label || 'Barramento NET'} • Aguardando/Transmitindo via TCP PCM.`
      : 'Ative para abrir o servidor TCP PCM compatível com o aplicativo Simple Protocol Player.';
  }
  if (toggleBtn) {
    toggleBtn.classList.toggle('active', isOn);
    toggleBtn.textContent = isOn ? '⏹ Parar Transmissão' : '▶ Iniciar Transmissão';
  }
  if (errBanner) {
    if (ns.error) {
      errBanner.textContent = `⚠️ Erro ao iniciar servidor TCP: ${ns.error}`;
      errBanner.classList.remove('hidden');
    } else {
      errBanner.classList.add('hidden');
    }
  }

  const ipEl = document.getElementById('netDisplayIp');
  const portEl = document.getElementById('netDisplayPort');
  const rateEl = document.getElementById('netDisplayRate');
  const fmtEl = document.getElementById('netDisplayFormat');
  const fwEl = document.getElementById('netFirewallCmd');
  const clientsEl = document.getElementById('netClientsList');

  if (ipEl) ipEl.textContent = ns.primary_ip || '127.0.0.1';
  if (portEl) portEl.textContent = String(port);
  if (rateEl) rateEl.textContent = `${rate} Hz`;
  if (fmtEl) fmtEl.textContent = `${channels === 1 ? 'Mono (1 ch)' : 'Stereo (2 ch)'} • 16-bit PCM`;
  if (fwEl) fwEl.textContent = `sudo ufw allow ${port}/tcp`;

  if (clientsEl) {
    if (!isOn) {
      clientsEl.textContent = 'Servidor desligado';
      clientsEl.classList.remove('has-clients');
    } else if (ns.clients && ns.clients.length > 0) {
      clientsEl.textContent = ns.clients.map(c => `📱 ${c}`).join('  •  ');
      clientsEl.classList.add('has-clients');
    } else {
      clientsEl.textContent = 'Aguardando conexão do Simple Protocol Player...';
      clientsEl.classList.remove('has-clients');
    }
  }
}

function populateNetworkStreamForm() {
  const ns = networkStream || {};
  const selSrc = document.getElementById('selNetSourceMode');
  const inpPort = document.getElementById('inpNetPort');
  const selRate = document.getElementById('selNetRate');
  const selCh = document.getElementById('selNetChannels');
  const selEng = document.getElementById('selNetEngine');
  const selLat = document.getElementById('selNetLatency');
  const chkAuto = document.getElementById('chkNetAutoStart');

  if (selSrc) selSrc.value = ns.source_mode || 'bus_net';
  if (inpPort) inpPort.value = String(ns.port || 4711);
  if (selRate) selRate.value = String(ns.rate || 48000);
  if (selCh) selCh.value = String(ns.channels || 2);
  if (selEng) selEng.value = ns.engine || 'low_latency';
  if (selLat) selLat.value = String(ns.latency_msec || 10);
  if (chkAuto) chkAuto.checked = !!ns.auto_start;
}

function openNetworkStreamModal() {
  const modal = document.getElementById('networkStreamModal');
  if (!modal) return;
  fetch('/api/network_stream')
    .then(r => r.json())
    .then(data => {
      if (data.success && data.network_stream) {
        networkStream = data.network_stream;
      }
      populateNetworkStreamForm();
      updateNetworkStreamUi();
      modal.classList.remove('hidden');
    })
    .catch(() => {
      populateNetworkStreamForm();
      updateNetworkStreamUi();
      modal.classList.remove('hidden');
    });
}

function closeNetworkStreamModal() {
  const modal = document.getElementById('networkStreamModal');
  if (modal) modal.classList.add('hidden');
}

function readNetworkFormPayload(overrideEnabled) {
  const selSrc = document.getElementById('selNetSourceMode');
  const inpPort = document.getElementById('inpNetPort');
  const selRate = document.getElementById('selNetRate');
  const selCh = document.getElementById('selNetChannels');
  const selEng = document.getElementById('selNetEngine');
  const selLat = document.getElementById('selNetLatency');
  const chkAuto = document.getElementById('chkNetAutoStart');

  const payload = {
    source_mode: selSrc ? selSrc.value : ((networkStream && networkStream.source_mode) || 'bus_net'),
    port: inpPort ? (parseInt(inpPort.value) || 4711) : ((networkStream && networkStream.port) || 4711),
    rate: selRate ? (parseInt(selRate.value) || 48000) : ((networkStream && networkStream.rate) || 48000),
    channels: selCh ? (parseInt(selCh.value) || 2) : ((networkStream && networkStream.channels) || 2),
    engine: selEng ? selEng.value : ((networkStream && networkStream.engine) || 'low_latency'),
    latency_msec: selLat ? (parseInt(selLat.value) || 10) : ((networkStream && networkStream.latency_msec) || 10),
    auto_start: chkAuto ? !!chkAuto.checked : !!(networkStream && networkStream.auto_start)
  };
  if (typeof overrideEnabled === 'boolean') {
    payload.enabled = overrideEnabled;
  }
  return payload;
}

async function toggleNetworkStream() {
  const currentlyOn = !!(networkStream && networkStream.enabled);
  const modal = document.getElementById('networkStreamModal');
  const modalOpen = modal && !modal.classList.contains('hidden');

  try {
    let res;
    if (modalOpen) {
      const payload = readNetworkFormPayload(!currentlyOn);
      res = await fetch('/api/network_stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
    } else {
      res = await fetch('/api/network_stream/toggle', { method: 'POST' });
    }
    const data = await res.json();
    if (data.network_stream) {
      networkStream = data.network_stream;
    }
    updateNetworkStreamUi();
    if (data.success) {
      if (networkStream.enabled) {
        showToast(`📱 Transmissão ativa em ${networkStream.primary_ip}:${networkStream.port}!`);
      } else {
        showToast('⏹ Transmissão de áudio na rede encerrada.');
      }
    } else {
      showToast(`⚠️ Erro na transmissão: ${data.error || 'Falha ao iniciar'}`);
    }
  } catch (err) {
    console.error('Error toggling network stream:', err);
    showToast('Erro ao comunicar com o servidor');
  }
}

async function saveNetworkStreamSettings() {
  const payload = readNetworkFormPayload();
  try {
    const res = await fetch('/api/network_stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.network_stream) {
      networkStream = data.network_stream;
    }
    populateNetworkStreamForm();
    updateNetworkStreamUi();
    if (data.success) {
      showToast(networkStream.enabled
        ? `💾 Aplicado! Transmitindo em ${networkStream.primary_ip}:${networkStream.port}`
        : '💾 Configurações de rede salvas!');
    } else {
      showToast(`⚠️ Erro: ${data.error || 'Falha ao aplicar'}`);
    }
  } catch (err) {
    console.error('Error saving network stream:', err);
    showToast('Erro ao salvar configurações de rede');
  }
}
