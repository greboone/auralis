# 🎛️ Auralis

Console de mixagem de áudio, roteador de cabos virtuais, *patchbay* PipeWire e transmissor de áudio em rede local para **Linux** (PipeWire / `pipewire-pulse`).

> 🤖 **Nota:** Este projeto foi desenvolvido com auxílio de Inteligência Artificial (feito por IA).

![Auralis](static/favicon.svg)

---

## ✨ Funcionalidades

### 1. Entradas Físicas (`Q1` — 4 canais)
- **MIC 1–3** e **ENTRADA 4 / Áudio do Sistema** com detecção automática de dispositivos ALSA, USB e Bluetooth.
- Centralização estéreo automática para microfones mono via grafo nativo do PipeWire.
- Controles individuais de volume, mute, qualidade/latência e painel de FX/DSP (Equalizador de 3 bandas e Noise Gate).

### 2. Cabos Virtuais Dedicados (`Q3` — 5 canais)
- `VM_System` — **Desktop / Geral** (navegador, sistema e apps padrão)
- `VM_Game` — **Jogos / Games** (Steam, Proton/Wine, emuladores)
- `VM_Voice` — **Voz / Discord / Chat** (Discord, Vesktop, TeamSpeak, Zoom, Telegram)
- `VM_Music` — **Música / Media** (Spotify, YouTube Music, VLC)
- `VM_Aux` — **Sons / Aux / SFX** (soundboard, alertas do OBS)

### 3. Matriz de Roteamento & Saídas Master (`Q2` — 6 barramentos)
- **`A1` – `A4`**: até 4 saídas físicas simultâneas (headsets USB/wireless, saída P2, HDMI, Bluetooth com seleção de codec A2DP).
- **`B1` (Broadcast / Microfone Virtual)**: expõe a fonte `Auralis - Microfone Virtual (B1)` (`VM_Mic_Out`) para Discord, OBS, Zoom e Google Meet.
- **`NET` (Rede Local / Celular)**: barramento dedicado (`VM_Network`) com fader, mute e VU-meter independentes para transmitir áudio via Wi-Fi para o celular.

### 4. Motor de Baixa Latência (`PipeWire Direct`)
- **PipeWire Direct (`pw-link`)**: conecta canais virtuais e microfones diretamente no grafo nativo do PipeWire com **0 ms de buffer extra** e fallback automático para `module-loopback`.
- **Controle real de Quantum**: presets prontos (**Competitivo / eSports** `128 smp / ~2.7 ms`, **Equilibrado** `256 smp / ~5.3 ms`, **Jogos Pesados** `512 smp / ~10.7 ms`, **Audiófilo**) e ajuste manual de `clock.rate`, `clock.quantum` e `clock.min-quantum`.

### 5. Transmissão de Áudio na Rede Local (Simple Protocol Player)
- Transmite áudio PCM `s16le` em tempo real para celulares Android usando o aplicativo **Simple Protocol Player**.
- **Motor Ultra-Baixa Latência (`net_streamer.py`)**: captura sob demanda (`parec`), `TCP_NODELAY`, prioridade Wi-Fi (`IP_TOS`), buffer TCP limitado e alinhamento estrito por frame PCM (evita acúmulo de atraso em oscilações de Wi-Fi).
- Também suporta o módulo nativo `module-simple-protocol-tcp` do PipeWire.
- Exibe IP local, porta TCP (padrão `4711`), taxa (`48000` / `44100` / `24000` / `22050 Hz`), Estéreo/Mono e dispositivos conectados ao vivo.

### 6. Roteador Inteligente de Aplicativos (`Q4`)
- Detecta automaticamente programas emitindo áudio e classifica por metadados nativos do Linux/PipeWire (`media.role`, categorias FreeDesktop `.desktop` inclusive Flatpak, e runtimes Wine/Proton/Steam):
  - Comunicação/VoIP → **Voz / Discord (`VM_Voice`)**
  - Jogos → **Jogos / Games (`VM_Game`)**
  - Demais / não determinados → **Desktop / Geral (`VM_System`)**
- Regras personalizadas salvas de forma persistente em `config.json` (`app_rules`) entre reinicializações.

### 7. Interface Web 60 FPS & Bandeja do Sistema
- Painel web escuro em 4 quadrantes com VU-meters em `<canvas>` 60 FPS, *peak hold* e faders calibrados em dB (duplo clique volta para `0.0 dB`).
- Ícone na bandeja do sistema (AppIndicator3 / GTK3) com atalhos rápidos para abrir o painel, ativar como padrão do sistema, ligar/desligar transmissão em rede, reiniciar áudio, mute geral e reset de fábrica.

---

## 📋 Requisitos

- **Linux** com **PipeWire** + `pipewire-pulse` (`pactl`, `pw-link`, `pw-metadata`, `parec`)
- **Python 3.10+** (`python3-venv`)
- Dependências Python (instaladas automaticamente pelo `./run.sh`): `pulsectl`, `aiohttp`
- Opcional (ícone na bandeja): `gir1.2-ayatanaappindicator3-0.1` / `python3-gi`

---

## 🚀 Instalação e Execução

```bash
git clone <url-do-repositorio>
cd <pasta-do-projeto>
./run.sh
```

Na primeira execução, `./run.sh` cria o ambiente virtual `.venv` com `--system-site-packages`, instala `pulsectl` e `aiohttp`, inicia o motor de áudio e abre o painel em `http://127.0.0.1:8765`.

### Opções de linha de comando

```bash
./run.sh --no-browser       # Inicia sem abrir o navegador
./run.sh --no-tray          # Inicia sem ícone na bandeja do sistema
./run.sh --port 9000        # Usa outra porta para o painel web
./run.sh --host 0.0.0.0     # Expõe o painel web na rede local
./run.sh --clean            # Descarrega dispositivos virtuais e sai
./run.sh --reset-and-exit   # Remove configurações, restaura hardware físico e sai
```

### Menu de Aplicativos (Linux)
Instale o atalho `.desktop` ajustando os caminhos `Exec` e `Icon` em [auralis.desktop](auralis.desktop) para a pasta do projeto:

```bash
cp auralis.desktop ~/.local/share/applications/
```

---

## 🎧 Configuração Rápida

### Discord / Vesktop / OBS
- **Microfone (Entrada):** `Auralis - Microfone Virtual (B1)`
- **Saída (Chat):** `Auralis - Discord / Chat` (`VM_Voice`)
- **Áudio do Desktop (OBS):** `Auralis - Desktop (Geral)` (`VM_System`) ou canais separados (`VM_Game`, `VM_Music`)

### Celular Android (Simple Protocol Player)
1. Clique em **📱 Rede / Celular** no topo do painel (ou em **▶ LIGAR STREAM** no canal `NET`).
2. Com o celular na mesma rede Wi-Fi, abra o **Simple Protocol Player** e informe o **IP**, **Porta** (`4711`), **Sample Rate** (`48000 Hz`) e **Stereo/Mono** exibidos no painel.
3. Para menor atraso, reduza o **Buffer** no app para `20–50 ms` (em Wi-Fi 5 GHz).
4. Se o firewall do Linux (`ufw`) bloquear a porta:
   ```bash
   sudo ufw allow 4711/tcp
   ```

---

## 🗂️ Estrutura do Projeto

```text
.
├── main.py              # Ponto de entrada (CLI, sinais, ciclo de vida e shutdown seguro)
├── audio_engine.py      # Motor PipeWire/PulseAudio, roteamento, VU-meters, auto-roteamento e config
├── net_streamer.py      # Servidor TCP PCM ultra-baixa latência para Simple Protocol Player
├── server.py            # Servidor HTTP REST + WebSocket (aiohttp)
├── tray.py              # Ícone na bandeja do sistema (GTK3 / AppIndicator3)
├── static/
│   ├── index.html       # Console web em 4 quadrantes + modais
│   ├── js/app.js        # Lógica do mixer, WebSocket e VU-meters Canvas 60 FPS
│   ├── css/style.css    # Tema escuro estilo estúdio
│   └── favicon.svg      # Ícone vetorial
├── run.sh               # Script de inicialização e criação do .venv
├── auralis.desktop      # Atalho para o menu de aplicativos Linux
├── config.json          # Estado persistido (rotas, volumes, qualidade, app_rules, rede)
└── AGENTS.md            # Guia técnico e invariantes para agentes de código
```
