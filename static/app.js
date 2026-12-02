'use strict';

const keyLabels = {unknown:'Положение ключа пока не указано', concierge:'Ключ у консьержа — сначала зайдите за ключом', laundry:'Ключ в постирочной — можно идти сразу туда'};
const issueLabels = {pending:'На рассмотрении', in_progress:'В работе', resolved:'Решено', rejected:'Отклонено'};
const state = {
  laundryKeys: [],
  user: null, machines: [], bookings: [], dates: [], date: null,
  building: 'all', availability: [], csrf: null,
  today: null, currentTime: null, emailMode: "disabled", slotMinutes: 60, pendingBooking: null, requestSeq: 0,
};

const el = (id) => document.getElementById(id);
const safe = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c]));

const WASHER_SVG = `<svg viewBox="0 0 40 48" fill="none" aria-hidden="true"><rect x="5" y="3" width="30" height="42" rx="5" stroke="#576be6" stroke-width="2"/><path d="M5 13h30" stroke="#576be6" stroke-width="2"/><circle cx="20" cy="28" r="10.3" stroke="#576be6" stroke-width="2"/><path d="M13 30q6-8 14 0" stroke="#94a6fe" stroke-width="2" stroke-linecap="round"/><circle cx="11" cy="8" r="2" fill="#576be6"/><circle cx="17" cy="8" r="2" fill="#93a3f6"/><rect x="25" y="6" width="6" height="4" rx="1" fill="#576be6"/></svg>`;

async function api(path, options = {}) {
  const headers = { 'Accept': 'application/json', ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...options.headers };
  if (options.method && options.method !== 'GET') headers['X-CSRF-Token'] = state.csrf;
  let response;
  try { response = await fetch(path, { credentials: 'same-origin', ...options, headers }); }
  catch { throw new Error('Не удалось связаться с сервером. Проверьте подключение.'); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const validation = Array.isArray(data.detail) ? 'Проверьте введённые данные.' : null;
    throw new Error(data.error || (typeof data.detail === 'string' ? data.detail : null) || validation || 'Не удалось выполнить действие.');
  }
  return data;
}

function dayText(dateStr, options) {
  return new Intl.DateTimeFormat('ru-RU', { timeZone: 'UTC', ...options }).format(new Date(`${dateStr}T12:00:00Z`));
}
function datetimeText(iso) {
  return `${dayText(iso.slice(0, 10), { day: 'numeric', month: 'long' })}, ${iso.slice(11, 16)}`;
}
function timeEnd(startAt) {
  const [hh, mm] = startAt.slice(11, 16).split(':').map(Number);
  const minutes = hh * 60 + mm + state.slotMinutes;
  return `${String(Math.floor(minutes/60)).padStart(2, '0')}:${String(minutes%60).padStart(2, '0')}`;
}
function currentMoscowSlotBoundary() {
  return `${state.today}T${state.currentTime}:00`;
}
function isUpcoming(booking) {
  return booking.status === 'active' && booking.end_at > currentMoscowSlotBoundary();
}
function toast(message, type='success') {
  const node = document.createElement('div');
  node.className = `toast ${type === 'error' ? 'error' : ''}`;
  node.textContent = message;
  el('toastRegion').appendChild(node);
  setTimeout(() => node.remove(), 4500);
}

function renderAuth() {
  const area = el('authArea');
  if (state.user) {
    const initials = [...state.user.name][0]?.toUpperCase() || 'П';
    area.innerHTML = `<span class="user-pill" title="${safe(state.user.email)}"><span class="user-avatar">${safe(initials)}</span><span class="user-name">${safe(state.user.name)}</span></span><button class="btn btn-quiet logout-button" data-action="logout">Выйти</button>`;
  } else {
    area.innerHTML = `<button class="btn btn-quiet" data-action="login">Войти</button><button class="btn btn-primary btn-small" data-action="register">Регистрация <span aria-hidden="true">↗</span></button>`;
  }
}
function renderBuildingTabs() {
  const buildings = ['all', ...new Set(state.machines.map((m) => m.building))];
  el('buildingTabs').innerHTML = buildings.map((item) => `<button type="button" class="building-tab ${item === state.building ? 'active' : ''}" data-building="${safe(item)}" aria-pressed="${item === state.building}">${item === 'all' ? 'Все общежития' : safe(item)}</button>`).join('');
}
function renderDates() {
  el('dateTabs').innerHTML = state.dates.map((d, i) => {
    const dayName = i === 0 ? 'Сегодня' : i === 1 ? 'Завтра' : dayText(d, { weekday: 'short' });
    return `<button type="button" class="date-tab ${d === state.date ? 'active' : ''}" data-date="${d}" aria-pressed="${d === state.date}"><span class="day-label">${safe(dayName)}</span><span class="day-number">${safe(dayText(d, { day: 'numeric' }))}</span><span class="month-label">${safe(dayText(d, { month: 'short' }))}</span></button>`;
  }).join('');
}
function machineMarkup(machine, slots) {
  const free = slots.filter((s) => s.status === 'free').length;
  const slotMarkup = slots.map((slot) => {
    const disabled = slot.status !== 'free' || machine.status !== 'Работает';
    const label = slot.status === 'unavailable' ? 'Машина недоступна' : slot.status === 'past' ? 'Время прошло' : slot.status === 'booked' ? (slot.mine ? 'Ваша бронь' : 'Занято') : 'Свободно, бронировать';
    return `<button type="button" class="slot ${slot.status === 'booked' ? (slot.mine ? 'mine' : 'busy') : slot.status}" ${disabled ? 'disabled' : ''} data-start="${safe(slot.start_at)}" data-machine="${machine.id}" aria-label="${safe(machine.code)} — ${slot.time}, ${label}" title="${label}">${slot.time}${slot.mine ? ' ✓' : ''}</button>`;
  }).join('');
  return `<article class="machine-card"><div class="machine-details"><div class="machine-symbol">${WASHER_SVG}</div><div><div class="machine-title"><strong>${safe(machine.code)}</strong><span class="machine-badge">● ${safe(machine.status)}</span></div><div class="machine-model">${safe(machine.model)}</div><div class="machine-location"><span class="pin">⌖</span> ${safe(machine.location)}</div><div class="machine-capacity">${safe(machine.building)} · до ${machine.capacity_kg} кг</div></div></div><div class="machine-schedule"><div class="machine-slots-label"><strong>Свободные слоты</strong><span>${free ? `${free} из ${slots.length} свободно` : 'Нет свободного времени'}</span></div><div class="slot-grid">${slotMarkup}</div></div></article>`;
}
function renderMachines() {
  const visible = state.machines.filter((m) => state.building === 'all' || m.building === state.building);
  const byId = new Map(state.availability.map((x) => [x.machine_id, x.slots]));
  el('machineCount').textContent = `${visible.length} машин`;
  el('resultsSubtitle').textContent = `На ${dayText(state.date, { day: 'numeric', month: 'long', weekday: 'long' })}`;
  el('machines').innerHTML = visible.length ? visible.map((m) => machineMarkup(m, byId.get(m.id) || [])).join('') : '<div class="loading-card">Машин в этом общежитии пока нет.</div>';
}
function renderBookings() {
  const upcoming = state.bookings.filter(isUpcoming).sort((a, b) => a.start_at.localeCompare(b.start_at));
  const cancelled = state.bookings.filter((b) => b.status === 'cancelled').length;
  el('bookingCountTag').textContent = `${upcoming.length} / 2 активных`;
  if (!state.user) {
    el('bookingsContent').innerHTML = `<div class="empty-state"><div class="empty-icon">◷</div><h3>Здесь будут ваши брони</h3><p>Войдите в аккаунт, чтобы сохранять и просматривать записи.</p><button class="btn btn-primary" data-action="login">Войти в аккаунт</button></div>`;
    return;
  }
  if (!upcoming.length) {
    el('bookingsContent').innerHTML = `<div class="empty-state"><div class="empty-icon">◷</div><h3>Пока нет предстоящих стирок</h3><p>Забронируйте свободное время в расписании выше.</p><a href="#schedule" class="btn btn-secondary">Выбрать машинку →</a></div>${cancelled ? `<p class="booking-history">Отменённых бронирований: ${cancelled}</p>` : ''}`;
    return;
  }
  el('bookingsContent').innerHTML = upcoming.map((b) => `<article class="booking-card"><div class="booking-info"><div class="booking-icon">◎</div><div><strong>Машинка ${safe(b.code)}</strong><small>${safe(b.building)} · ${safe(b.location)} · Тестовая оплата${b.drying_requested ? ' · Сушка запрошена (демо)' : ''}</small></div></div><div class="booking-actions"><div class="booking-date">${safe(datetimeText(b.start_at))}–${safe(b.end_at.slice(11,16))}<small>${Math.round((new Date(b.end_at + "Z") - new Date(b.start_at + "Z"))/60000)} минут · МСК</small></div>${b.start_at > currentMoscowSlotBoundary() ? `<button type="button" class="btn btn-danger" data-cancel="${b.id}">Отменить</button>` : (b.dispute_status ? `<small>Обращение: ${safe(issueLabels[b.dispute_status] || b.dispute_status)}</small>` : `<button class="btn btn-secondary" data-dispute="${b.id}">Что-то пошло не так?</button>`)}</div></article>`).join('') + (cancelled ? `<p class="booking-history">Отменённых бронирований: ${cancelled}</p>` : '');
}

async function reloadAvailability() {
  const seq = ++state.requestSeq;
  el('machines').innerHTML = '<div class="loading-card">Обновляем свободные слоты…</div>';
  try {
    const data = await api(`/api/availability?date=${encodeURIComponent(state.date)}`);
    if (seq !== state.requestSeq) return;
    state.availability = data.availability;
    renderMachines();
  } catch (error) { if (seq === state.requestSeq) { el('machines').innerHTML = '<div class="loading-card">Не удалось загрузить расписание.</div>'; toast(error.message, 'error'); } }
}
async function reloadAfterMutation() {
  const data = await api('/api/bootstrap');
  state.user = data.user; state.bookings = data.bookings; state.machines = data.machines; state.laundryKeys = data.laundry_keys; 
  state.csrf = data.csrf_token; state.today = data.today; state.currentTime = data.current_time;
  renderAuth(); renderBookings(); renderKeys(); await renderAdmin();
  await reloadAvailability();
}

function closeModal() {
  el('modalBackdrop').hidden = true;
  document.body.style.overflow = '';
  el('modalBody').innerHTML = '';
}
function showModal(content) {
  el('modalBody').innerHTML = content;
  el('modalBackdrop').hidden = false;
  document.body.style.overflow = 'hidden';
  el('modalBody').querySelector('input')?.focus();
}
function authModal(mode='login') {
  const register = mode === 'register';
  showModal(`<div class="modal-kicker">${register ? 'ДОБРО ПОЖАЛОВАТЬ' : 'С ВОЗВРАЩЕНИЕМ'}</div><h2 id="modalTitle">${register ? 'Создать аккаунт' : 'Войти в WashTime'}</h2><p class="modal-subtitle">${register ? 'Зарегистрируйтесь, чтобы бронировать машинки без очередей.' : 'Войдите, чтобы посмотреть свои брони и записаться на стирку.'}</p><form id="authForm">${register ? `<div class="form-field"><label for="name">Ваше имя</label><input id="name" name="name" autocomplete="name" maxlength="70" minlength="2" required placeholder="Как вас зовут?"></div>` : ''}<div class="form-field"><label for="email">Электронная почта</label><input id="email" name="email" type="email" autocomplete="email" required maxlength="254" placeholder="name@example.com"></div><div class="form-field"><label for="password">Пароль</label><input id="password" name="password" type="password" autocomplete="${register ? 'new-password' : 'current-password'}" minlength="${register ? 8 : 1}" maxlength="200" required placeholder="${register ? 'Не менее 8 символов' : 'Ваш пароль'}"></div>${register ? `<div class="legal-checks"><label><input type="checkbox" id="termsAccepted" required> Принимаю <a href="/static/terms.html" target="_blank" rel="noopener">пользовательское соглашение</a>.</label><label><input type="checkbox" id="privacyAccepted" required> Даю отдельное <a href="/static/consent.html" target="_blank" rel="noopener">согласие на обработку персональных данных</a>. <a href="/static/privacy.html" target="_blank" rel="noopener">Политика конфиденциальности</a>.</label></div>` : ''}<div id="authError" class="auth-error" role="alert"></div><button class="btn btn-primary modal-submit" type="submit" id="authSubmit">${register ? 'Зарегистрироваться' : 'Войти'} →</button></form><p class="modal-switch">${register ? 'Уже есть аккаунт?' : 'Нет аккаунта?'} <button type="button" id="switchAuth">${register ? 'Войти' : 'Зарегистрироваться'}</button></p>`);
  el('switchAuth').addEventListener('click', () => authModal(register ? 'login' : 'register'));
  el('authForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = el('authSubmit');
    button.disabled = true;
    const originalLabel = button.textContent;
    button.textContent = register ? 'Отправляем код…' : 'Входим…';
    el('authError').classList.remove('visible');
    const payload = { email: el('email').value.trim(), password: el('password').value };
    if (register) Object.assign(payload, {name:el('name').value.trim(), terms_accepted:el('termsAccepted').checked, privacy_accepted:el('privacyAccepted').checked, legal_version:'2026-11-28-v1'});
    try {
      const result = await api(`/api/${register ? 'register' : 'login'}`, { method:'POST', body: JSON.stringify(payload) });
      if (register && result.verification_required) { verifyModal(result.token, payload.email, result.resend_after); return; }
      await afterAuth('Вы успешно вошли.');
    } catch (err) {
      const errorBlock = el('authError');
      if (errorBlock) { errorBlock.textContent = err.message; errorBlock.classList.add('visible'); }
    } finally { if (el('authSubmit') === button) { button.disabled = false; button.textContent = originalLabel; } }
  });
}

async function afterAuth(message) {
  closeModal();
  await reloadAfterMutation();
  toast(message);
  if (state.pendingBooking) {
    const booking = state.pendingBooking;
    state.pendingBooking = null;
    const slot = state.availability.find(x => x.machine_id === booking.machineId)?.slots.find(s => s.start_at === booking.startAt);
    if (slot?.status === 'free') confirmBookingModal(booking.machineId, booking.startAt);
    else toast('Слот изменился. Выберите другое время.', 'error');
  }
}
function verifyModal(token, email, seconds=60) {
  showModal(`<div class="modal-kicker">ПОДТВЕРЖДЕНИЕ ПОЧТЫ</div><h2 id="modalTitle">Введите код</h2><p class="modal-subtitle">${state.emailMode === "console" ? "Локальное демо: код выведен в терминал сервера, письмо не отправляется." : `Код из шести цифр отправлен на ${safe(email)}.`} Он действует 10 минут.</p><form id="verifyForm"><div class="form-field"><label for="verifyCode">Код подтверждения</label><input id="verifyCode" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required placeholder="000000"></div><div id="verifyError" class="auth-error" role="alert"></div><button id="verifySubmit" class="btn btn-primary modal-submit" type="submit">Подтвердить почту</button></form><p class="modal-switch"><button id="resendCode" type="button" disabled>Отправить повторно</button> · <button id="changeEmail" type="button">Изменить почту</button></p>`);
  const form = el('verifyForm'), resend = el('resendCode'), submit = el('verifySubmit'), error = el('verifyError');
  function report(message) { error.textContent = message; error.classList.add('visible'); }
  function countdown(secs) {
    const deadline = Date.now() + secs * 1000;
    const tick = () => {
      if (!resend.isConnected) return;
      const left = Math.max(0, Math.ceil((deadline-Date.now())/1000));
      resend.disabled = left > 0;
      resend.textContent = left ? `Повторить через ${left} с` : 'Отправить повторно';
      if (left) setTimeout(tick, 250);
    }; tick();
  }
  countdown(seconds);
  el('changeEmail').addEventListener('click', () => authModal('register'));
  form.addEventListener('submit', async ev => {
    ev.preventDefault(); submit.disabled=true;
    try {
      await api('/api/register/verify', {method:'POST', body:JSON.stringify({token, code:el('verifyCode').value.trim()})});
      await afterAuth('Почта подтверждена. Аккаунт создан!');
    } catch(err) { report(err.message); }
    finally { submit.disabled=false; }
  });
  resend.addEventListener('click', async () => {
    resend.disabled=true;
    try {
      const result=await api('/api/register/resend', {method:'POST',body:JSON.stringify({token})});
      error.classList.remove('visible'); toast(state.emailMode === 'console' ? 'Новый код в терминале сервера.' : 'Новый код отправлен.'); countdown(result.resend_after || 60);
    } catch(err) { report(err.message); resend.disabled=false; }
  });
}

function confirmBookingModal(machineId, startAt) {
  const active = state.bookings.filter(isUpcoming);
  if (active.length >= 2) { toast('У вас уже две активные брони.', 'error'); return; }
  if (active.some(b => b.machine_id === machineId)) { toast('Вы уже забронировали эту машинку.', 'error'); return; }
  const m = state.machines.find((machine) => machine.id === machineId);
  if (!m) { toast('Машинка не найдена.', 'error'); return; }
  showModal(`<div class="modal-kicker">ПОЧТИ ГОТОВО</div><h2 id="modalTitle">Подтвердить бронь</h2><p class="modal-subtitle">Проверьте детали перед подтверждением.</p><div class="booking-modal-summary"><div class="summary-row"><span>Машина</span><strong>${safe(m.code)} · ${safe(m.model)}</strong></div><div class="summary-row"><span>Общежитие</span><strong>${safe(m.building)}</strong></div><div class="summary-row"><span>Дата</span><strong>${safe(dayText(startAt.slice(0,10), {day:'numeric', month:'long', weekday:'long'}))}</strong></div><div class="summary-row"><span>Время</span><strong>${safe(startAt.slice(11,16))}–${safe(timeEnd(startAt))} МСК</strong></div></div><label class="drying-option"><input type="checkbox" id="dryingRequested" role="switch"><span><strong>Добавить сушку</strong><small>Демо: пожелание сохранится, время сушилки не бронируется.</small></span></label><div class="test-payment-note"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 2.5 21 6v6.5c0 5.2-3.9 8.3-9 9.5-5.1-1.2-9-4.3-9-9.5V6l9-3.5Z" stroke="currentColor" stroke-width="2"/><path d="m8 12 3 3 5-6" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg><div><strong>Тестовая оплата: 0 ₽</strong>Это демонстрация оплаты. Деньги не списываются, банковские данные не нужны.</div></div><button type="button" id="confirmBooking" class="btn btn-primary modal-submit">Подтвердить бронирование →</button><p class="modal-switch"><button type="button" id="backToSchedule">Вернуться к расписанию</button></p>`);
  el('backToSchedule').addEventListener('click', closeModal);
  el('confirmBooking').addEventListener('click', async () => {
    const button = el('confirmBooking'); button.disabled = true; button.textContent = 'Бронируем…';
    try {
      await api('/api/reservations', { method: 'POST', body: JSON.stringify({machine_id: machineId, start_at: startAt, drying_requested: el('dryingRequested').checked}) });
      closeModal();
      await reloadAfterMutation();
      toast('Готово! Время успешно забронировано.');
      el('bookings').scrollIntoView({behavior:'smooth'});
    } catch(err) {
      toast(err.message, 'error'); closeModal(); await reloadAvailability();
    }
  });
}
function issueModal(id) {
  showModal(`<h2 id="modalTitle">Что-то пошло не так?</h2><p>Сообщите администратору о проблеме с машинкой. Реальных списаний и возвратов нет.</p><form id="issueForm"><div class="form-field"><label for="issueReason">Причина</label><select id="issueReason" required><option value="start">Машинка не запускается</option><option value="fault">Неисправность</option><option value="other">Другое</option></select></div><div class="form-field"><label for="issueComment">Комментарий (не указывайте личные данные)</label><textarea id="issueComment" maxlength="1000"></textarea></div><button class="btn btn-primary modal-submit" type="submit">Отправить обращение</button></form>`);
  el('issueForm').addEventListener('submit', async e => { e.preventDefault(); const button=e.target.querySelector('button'); button.disabled=true; try { await api(`/api/reservations/${id}/dispute`, {method:'POST',body:JSON.stringify({reason:el('issueReason').value,comment:el('issueComment').value})}); closeModal(); await reloadAfterMutation(); toast('Обращение на рассмотрении.'); } catch(err) { button.disabled=false; toast(err.message,'error'); } });
}
async function cancelBooking(id, button) {
  if (!window.confirm('Отменить бронирование? Это время снова станет доступно другим пользователям.')) return;
  button.disabled = true;
  try {
    await api(`/api/reservations/${id}`, {method:'DELETE'});
    await reloadAfterMutation();
    toast('Бронирование отменено. Слот снова свободен.');
  } catch(err) { button.disabled = false; toast(err.message,'error'); }
}

async function init() {
  try {
    const data = await api('/api/bootstrap');
    Object.assign(state, {
      user: data.user, machines: data.machines, bookings: data.bookings, laundryKeys: data.laundry_keys,
      dates: data.dates, csrf: data.csrf_token, today: data.today, currentTime: data.current_time, slotMinutes: data.slot_minutes, emailMode: data.email_mode,
    });
    // If all today's time slots have started, open tomorrow by default.
    state.date = data.current_time >= data.slot_times[data.slot_times.length - 1] && data.dates.length > 1 ? data.dates[1] : data.dates[0];
    renderAuth(); renderBuildingTabs(); renderDates(); renderBookings(); renderKeys(); await renderAdmin();
    await reloadAvailability();
  } catch (error) {
    el('machines').innerHTML = '<div class="loading-card">Сервер недоступен. Перезагрузите страницу.</div>';
    toast(error.message, 'error');
  }
}

document.addEventListener('click', async (event) => {
  const target = event.target.closest('button');
  if (!target) return;
  if (target.dataset.date) { state.date = target.dataset.date; renderDates(); await reloadAvailability(); return; }
  if (target.dataset.building) { state.building = target.dataset.building; renderBuildingTabs(); renderMachines(); renderKeys(); return; }
  if (target.dataset.start) {
    const booking = {machineId: Number(target.dataset.machine), startAt: target.dataset.start};
    if (!state.user) { state.pendingBooking = booking; authModal('login'); }
    else confirmBookingModal(booking.machineId, booking.startAt);
    return;
  }
  if (target.dataset.dispute) { issueModal(Number(target.dataset.dispute)); return; }
  if (target.dataset.cancel) { await cancelBooking(Number(target.dataset.cancel), target); return; }
  if (target.dataset.action === 'register') { authModal('register'); return; }
  if (target.dataset.action === 'login') { authModal('login'); return; }
  if (target.dataset.action === 'logout') {
    try { await api('/api/logout', {method:'POST'}); state.pendingBooking=null; await reloadAfterMutation(); toast('Вы вышли из аккаунта.'); }
    catch(err) { toast(err.message,'error'); }
  }
});

el('closeModal').addEventListener('click', closeModal);
el('modalBackdrop').addEventListener('click', (ev) => { if (ev.target === el('modalBackdrop')) closeModal(); });
document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && !el('modalBackdrop').hidden) closeModal(); });
el('mobileMenu').addEventListener('click', () => { const nav = document.querySelector('.main-nav'); nav.classList.toggle('open'); el('mobileMenu').setAttribute('aria-expanded', String(nav.classList.contains('open'))); });
document.querySelectorAll('.main-nav a').forEach((a) => a.addEventListener('click', () => { document.querySelector('.main-nav').classList.remove('open'); el('mobileMenu').setAttribute('aria-expanded', 'false'); }));

function renderKeys() {
  el('keyStatus').innerHTML = state.laundryKeys.filter(k => state.building === 'all' || k.building === state.building).map(k => `<p><strong>${safe(k.building)}</strong> · ${safe(keyLabels[k.location])}${k.updated_at ? `<small>Обновлено: ${safe(datetimeText(k.updated_at))} МСК</small>` : ''}</p>`).join('');
}
async function renderAdmin() {
  const panel = el('adminPanel');
  panel.hidden = !state.user?.is_admin;
  if (panel.hidden) { el('adminDisputes').replaceChildren(); return; }
  el('adminKeys').innerHTML = '<h3>Где ключ?</h3>' + state.laundryKeys.map(k => `<div class="admin-row"><strong>${safe(k.building)}</strong><span>${safe(keyLabels[k.location])}</span><button class="btn btn-secondary" data-key-building="${safe(k.building)}" data-key-location="concierge">У консьержа</button><button class="btn btn-secondary" data-key-building="${safe(k.building)}" data-key-location="laundry">В постирочной</button></div>`).join('');
  el('adminMachines').innerHTML = state.machines.map(m => `<div class="admin-row"><strong>${safe(m.code)} · ${safe(m.building)}</strong><span>${safe(m.status)}</span><button class="btn btn-secondary" data-machine-status="${m.id}" data-status="${m.status === 'Работает' ? 'Не работает' : 'Работает'}">${m.status === 'Работает' ? 'Отключить бронирование' : 'Машина исправна'}</button></div>`).join('');
  try {
    const data = await api('/api/admin/disputes');
    if (!state.user?.is_admin) return;
    el('adminDisputes').innerHTML = data.disputes.map(d => `<article class="admin-issue"><strong>${safe(d.code)} · ${safe(d.building)} · Бронь №${d.booking_id}</strong><p>${safe(d.user_name)} · ID ${d.user_id} · ${safe(datetimeText(d.created_at))}</p><p>${safe({start:'Машинка не запускается',fault:'Неисправность',other:'Другое'}[d.reason])}: ${safe(d.comment)}</p><p>Статус: ${safe(issueLabels[d.status])}</p><div class="admin-row">${Object.entries(issueLabels).map(([v,label]) => `<button class="btn btn-secondary" data-issue-id="${d.booking_id}" data-status="${v}" ${v === d.status ? 'disabled' : ''}>${label}</button>`).join('')}</div></article>`).join('') || '<p>Обращений пока нет.</p>';
  } catch(e) { el('adminDisputes').textContent = e.message; }
}
el('refreshAdmin').addEventListener('click', renderAdmin);
document.addEventListener('click', async event => {
  const b = event.target.closest('button');
  if (!b) return;
  let path, payload, method = 'PATCH';
  if (b.dataset.keyBuilding) { path = '/api/admin/keys'; method = 'PUT'; payload = {building:b.dataset.keyBuilding, location:b.dataset.keyLocation}; }
  else if (b.dataset.issueId) { path = `/api/admin/disputes/${b.dataset.issueId}`; payload = {status:b.dataset.status}; }
  else if (b.dataset.machineStatus) { path = `/api/admin/machines/${b.dataset.machineStatus}`; payload = {status:b.dataset.status}; }
  else return;
  b.disabled = true;
  try { await api(path, {method, body:JSON.stringify(payload)}); await reloadAfterMutation(); toast('Изменения сохранены.'); }
  catch(e) { toast(e.message, 'error'); }
  finally { b.disabled = false; }
});
init();
setInterval(() => { if (el("modalBackdrop").hidden) reloadAfterMutation().catch(() => {}); }, 30000);
