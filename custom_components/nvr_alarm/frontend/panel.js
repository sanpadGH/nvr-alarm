// /nvr-alarm -> ultimas detecciones
// /nvr-alarm?camara=cam_norte&momento=1798000000 -> directo y grabacion (lo que abre el aviso)
const SENSOR = /^binary_sensor\.(cam_\w+|doorbell)_(person|pet|vehicle)_detection$/;
const DIAS = 7;
const PAGINA = 5; // eventos por camara al abrir; "Ver más" añade MAS
const MAS = 20;
const TIPO = { person: "Persona", pet: "Animal", vehicle: "Vehículo" };
const PAUSA = 120; // segundos sin detectar para contar una deteccion nueva, como en el aviso
const FLECHA = '<svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor"><path d="M20 11H7.8l5.6-5.6L12 4l-8 8 8 8 1.4-1.4L7.8 13H20z"/></svg>';
const MENU = '<svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor"><path d="M3 6h18v2H3zm0 5h18v2H3zm0 5h18v2H3z"/></svg>';
const ICONO = {
  vehicle: '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="M4 12l2-5.5c.3-.9 1-1.5 2-1.5h8c1 0 1.7.6 2 1.5l2 5.5v6H4z"/><path d="M4 12h16M6 18v2M18 18v2M7.5 15h.01M16.5 15h.01"/></svg>',
  person: '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="8" r="3.5"/><path d="M5 20c0-4 3-6.5 7-6.5s7 2.5 7 6.5"/></svg>',
  pet: '<svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor" aria-hidden="true"><ellipse cx="5" cy="11" rx="1.9" ry="2.5"/><ellipse cx="9.3" cy="6.6" rx="1.9" ry="2.6"/><ellipse cx="14.7" cy="6.6" rx="1.9" ry="2.6"/><ellipse cx="19" cy="11" rx="1.9" ry="2.5"/><path d="M12 11.5c-2.8 0-5.6 3.4-5.6 5.8 0 1.7 1.2 2.5 2.6 2.5 1.2 0 1.900-.6 3-.6s1.800.6 3 .6c1.400 0 2.600-.8 2.600-2.500 0-2.400-2.800-5.800-5.600-5.800z"/></svg>',
};
const BASE = `
  :host { display: block; min-height: 100vh; box-sizing: border-box; background: var(--primary-background-color);
    color: var(--primary-text-color); font-family: var(--ha-font-family-body, system-ui, sans-serif);
    padding: env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left); }
  header { display: flex; align-items: center; gap: 4px; height: 56px; padding: 0 12px 0 4px; }
  button { font: inherit; color: inherit; background: none; border: 0; min-height: 44px; cursor: pointer; }
  button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  #volver, #menu { width: 44px; padding: 0; display: grid; place-items: center; }
  h1 { font-size: 20px; font-weight: 500; margin: 0; }
  [hidden] { display: none !important; }`;

class NvrAlarmPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._cambio = () => this._abre();
  }
  set hass(h) {
    this._hass = h;
    this._abre();
    if (this._clave === "") {
      const firma = this._sensores().map((e) => h.states[e].state + h.states[e].last_changed).join();
      if (this._firma && firma !== this._firma) this._carga();
      this._firma = firma;
    }
  }
  connectedCallback() {
    window.addEventListener("location-changed", this._cambio);
    window.addEventListener("popstate", this._cambio);
    this._abre();
  }
  disconnectedCallback() {
    window.removeEventListener("location-changed", this._cambio);
    window.removeEventListener("popstate", this._cambio);
    this._para();
    this._clave = null;
  }
  _para() {
    this.shadowRoot.querySelectorAll("video").forEach((v) => {
      v.pause();
      v.removeAttribute("src");
      v.load();
    });
  }
  _abre() {
    if (!this._hass || !this.isConnected || !location.pathname.startsWith("/nvr-alarm")) return;
    if (this._clave === location.search) return;
    this._clave = location.search;
    this._firma = null;
    this._para();
    if (!location.search) {
      this._lista();
      return;
    }
    const p = new URLSearchParams(location.search);
    const camara = p.get("camara") || "";
    const momento = Number(p.get("momento"));
    const valido = /^[a-z0-9_]+$/.test(camara) && momento > 0;
    const entidad = this._camara(camara);
    const nombre = this._nombre(camara);
    // Si acaba de pasar, primero el directo; si no, primero la grabacion
    const reciente = Date.now() / 1000 - momento < 300;
    this.shadowRoot.innerHTML = `
      <style>
        ${BASE}
        main { display: grid; gap: 16px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 420px), 1fr));
          max-width: 1400px; margin: 0 auto; padding-bottom: 16px; }
        .barra { display: flex; align-items: center; justify-content: space-between; padding: 0 16px; min-height: 44px; }
        h2 { font-size: 16px; font-weight: 500; margin: 0; }
        #repetir { color: var(--primary-color); padding: 0 4px; font-weight: 500; }
        .antes { order: -1; }
        .marco { position: relative; aspect-ratio: 16 / 9; background: #000; }
        video { width: 100%; height: 100%; display: block; }
        .aviso { position: absolute; inset: 0; display: grid; place-items: center; text-align: center; padding: 16px;
          color: #fff; pointer-events: none; }
      </style>
      <header>
        <button id="volver" aria-label="Ver todas las detecciones">${FLECHA}</button>
        <h1></h1>
      </header>
      <main>
        <section><div class="barra"><h2>En directo</h2></div>
          <div class="marco"><video id="directo" muted autoplay playsinline controls></video><div class="aviso" role="status">Conectando…</div></div></section>
        <section class="${reciente ? "" : "antes"}"><div class="barra"><h2 id="hora"></h2><button id="repetir" hidden>Repetir</button></div>
          <div class="marco"><video id="clip" muted autoplay playsinline controls></video><div class="aviso" role="status">Buscando la grabación…</div></div></section>
      </main>`;
    const $ = (s) => this.shadowRoot.querySelector(s);
    $("h1").textContent = valido ? nombre : "Cámaras";
    $("#volver").onclick = () => {
      if (this._desdeLista) history.back();
      else this._ve("/nvr-alarm", true);
      this._desdeLista = false;
    };
    if (!valido) {
      $("main").innerHTML = '<p style="padding:0 16px">Esta página se abre desde el aviso de una cámara.</p>';
      return;
    }
    $("#hora").textContent = "Grabación · " + new Date(momento * 1000).toLocaleString("es-ES", {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit",
      timeZone: this._hass.config?.time_zone });
    const clave = this._clave;
    this._pon($("#directo"), clave, "No se puede ver el directo",
      () => this._hass.callWS({ type: "camera/stream", entity_id: entidad, format: "hls" }));
    this._pon($("#clip"), clave, "No hay grabación de ese momento",
      () => this._hass.callWS({ type: "nvr_alarm/clip", camara, momento }));
    $("#clip").addEventListener("playing", () => { $("#repetir").hidden = false; });
    $("#repetir").onclick = () => {
      $("#clip").currentTime = 0;
      $("#clip").play().catch(() => {});
    };
  }
  _ve(ruta, reemplaza) {
    history[reemplaza ? "replaceState" : "pushState"](null, "", ruta);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: !!reemplaza } }));
  }
  _camara(camara) {
    const exacta = `camera.${camara}`;
    if (this._hass.states[exacta]) return exacta;
    const parecidas = Object.keys(this._hass.states).filter((e) => e.startsWith(`${exacta}_`));
    return parecidas.find((e) => e.endsWith("_main")) || parecidas[0] || exacta;
  }
  _nombre(camara) {
    if (camara === "doorbell") return "Timbre";
    return this._hass.states[`camera.${camara}`]?.attributes.friendly_name || camara;
  }
  _sensores() {
    return Object.keys(this._hass.states).filter((e) => SENSOR.test(e));
  }
  _lista() {
    this._desdeLista = false;
    this._max = this._max || {};
    this.shadowRoot.innerHTML = `
      <style>
        ${BASE}
        main { max-width: 640px; margin: 0 auto; padding-bottom: 24px; }
        #lista { padding: 0 16px; }
        h2 { font-size: 18px; font-weight: 500; margin: 0; padding: 8px 0; }
        section { margin-bottom: 20px; }
        ul { list-style: none; margin: 0 -16px; padding: 0; }
        li + li { border-top: 1px solid var(--divider-color, #e0e0e0); }
        li button { display: flex; align-items: center; gap: 16px; width: 100%; min-height: 56px; padding: 8px 16px; text-align: left; }
        @media (hover: hover) { li button:hover { background: var(--secondary-background-color, #eee); } }
        li button:active { background: var(--secondary-background-color, #eee); }
        .icono { flex: none; width: 40px; height: 40px; border-radius: 10px; display: grid; place-items: center; color: #fff; }
        .person { background: #1976d2; }
        .pet { background: #7340d9; }
        .vehicle { background: #4b7f1c; }
        .que { flex: 1; min-width: 0; font-size: 16px; }
        .hora { color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
        .mas { width: 100%; color: var(--primary-color); font-weight: 500; }
      </style>
      <header><button id="menu" aria-label="Abrir el menú">${MENU}</button><h1>Detecciones</h1></header>
      <main><div id="lista">Cargando…</div></main>`;
    this.shadowRoot.querySelector("#menu").onclick = () =>
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }));
    this._carga();
  }
  async _carga() {
    const sensores = this._sensores();
    const caja = this.shadowRoot.querySelector("#lista");
    let historia = {};
    try {
      if (sensores.length) {
        historia = await this._hass.callWS({
          type: "history/history_during_period", entity_ids: sensores,
          start_time: new Date(Date.now() - DIAS * 86400000).toISOString(),
          minimal_response: true, no_attributes: true,
        });
      }
    } catch (e) {
      if (this._clave === "" && !this._avisos) caja.textContent = "No se ha podido leer el historial. Vuelve a entrar para reintentarlo.";
      return;
    }
    const avisos = [];
    for (const [entidad, estados] of Object.entries(historia)) {
      const [, camara, tipo] = SENSOR.exec(entidad);
      let antes = null;
      for (const { s, lu, lc } of estados) {
        if (antes?.s === s) continue;
        const t = lc ?? lu;
        if (s === "on" && antes?.s === "off" && t - antes.t >= PAUSA) avisos.push({ camara, tipo, momento: Math.floor(t) });
        antes = { s, t };
      }
    }
    this._avisos = avisos.sort((a, b) => b.momento - a.momento);
    if (this._clave === "") {
      this._pinta();
      if (this._y) this._scroll().scrollTop = this._y;
      this._y = 0;
    }
  }
  _pinta() {
    const caja = this.shadowRoot.querySelector("#lista");
    if (!this._avisos.length) {
      caja.textContent = `No hay detecciones en los últimos ${DIAS} días.`;
      return;
    }
    const zona = { timeZone: this._hass.config?.time_zone };
    const dia = (ms) => new Date(ms).toLocaleDateString("es-ES", { weekday: "short", day: "numeric", ...zona });
    const hoy = dia(Date.now());
    const ayer = dia(Date.now() - 86400000);
    // _avisos va del mas reciente al mas antiguo: las camaras salen ya en ese orden
    const camaras = new Map();
    for (const a of this._avisos) camaras.set(a.camara, [...(camaras.get(a.camara) || []), a]);
    caja.textContent = "";
    for (const [camara, avisos] of camaras) {
      const max = this._max[camara] || PAGINA;
      const seccion = document.createElement("section");
      const h2 = document.createElement("h2");
      h2.textContent = this._nombre(camara);
      const ul = document.createElement("ul");
      for (const { tipo, momento } of avisos.slice(0, max)) {
        const d = dia(momento * 1000);
        const li = document.createElement("li");
        li.innerHTML = `<button><span class="icono ${tipo}">${ICONO[tipo]}</span><span class="que">${TIPO[tipo]}</span><span class="hora"></span></button>`;
        li.querySelector(".hora").textContent = (d === hoy ? "Hoy" : d === ayer ? "Ayer" : d[0].toUpperCase() + d.slice(1)) +
          " · " + new Date(momento * 1000).toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit", second: "2-digit", ...zona });
        li.querySelector("button").onclick = () => {
          this._y = this._scroll().scrollTop;
          this._ve(`/nvr-alarm?camara=${camara}&momento=${momento}`);
          this._scroll().scrollTop = 0;
          this._desdeLista = true;
        };
        ul.append(li);
      }
      seccion.append(h2, ul);
      if (avisos.length > max) {
        const mas = document.createElement("button");
        mas.className = "mas";
        mas.textContent = "Ver más";
        mas.setAttribute("aria-label", `Ver más de ${this._nombre(camara)}`);
        mas.onclick = () => {
          this._max[camara] = max + MAS;
          this._pinta();
        };
        seccion.append(mas);
      }
      caja.append(seccion);
    }
  }
  _scroll() {
    return document.scrollingElement || document.documentElement;
  }
  async _pon(video, clave, fallo, pide) {
    const aviso = video.nextElementSibling;
    const falla = () => { if (this._clave === clave) { aviso.textContent = fallo; aviso.hidden = false; } };
    video.muted = true; // el atributo no basta con innerHTML en iOS
    if (!video.canPlayType("application/vnd.apple.mpegurl")) {
      aviso.textContent = "Este navegador no reproduce el vídeo. Ábrelo en el iPhone.";
      return;
    }
    video.addEventListener("loadeddata", () => { aviso.hidden = true; });
    video.addEventListener("error", () => { if (video.hasAttribute("src")) falla(); });
    try {
      const { url } = await pide();
      if (this._clave !== clave) return;
      video.src = this._hass.hassUrl ? this._hass.hassUrl(url) : url;
      video.play().catch(() => {});
    } catch (e) {
      falla();
    }
  }
}
customElements.get("nvr-alarm-panel") || customElements.define("nvr-alarm-panel", NvrAlarmPanel);
