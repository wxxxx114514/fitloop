'use strict';
const $ = id => document.getElementById(id);
const inp = $('inp'), chat = $('chat');
const labels = {consult:'咨询',quick:'随口记',breakfast:'早餐',lunch:'午餐',dinner:'晚餐',
  snack:'加餐',train:'运动',weigh:'体重',sleep:'睡眠',goal:'目标'};
const slots = {breakfast:'早',lunch:'午',dinner:'晚',snack:'加餐'};
const drafts = {};
let state, mode = 'consult', editing = null, busy = false;

function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  el.textContent = text;
  return el;
}
function button(label, action) {
  const el = node('button', label);
  el.type = 'button';
  el.onclick = () => { if (!busy) action(); };
  return el;
}
function closeSide() { $('app').classList.remove('open'); }
function renderMeals(s) {
  $('meals').replaceChildren();
  $('empty').hidden = s.items.length !== 0;
  for (const item of s.items) {
    const card = node('div', '', 'meal');
    const title = node('div', '', 'row');
    const slot = item.slot || '';
    title.append(node('b', ['早','午','晚'].includes(slot) ? slot+'餐' : slot || '餐食'),
                 node('span', item.at || '', 'time'));
    const actions = node('div', '', 'row');
    const btns = node('div', '');
    btns.append(button('编辑', () => {
      const key = Object.keys(slots).find(k => slots[k] === slot) || 'snack';
      choose(key, item);
    }), button('删除', () => {
      if (confirm('删除「'+item.desc+'」并重算今天的摄入？')) {
        closeSide();
        submitAction({kind:'eat',op:'drop',id:item.id});
      }
    }));
    actions.append(node('small', item.skipped ? '未进餐' : Math.round(item.kcal)+' 大卡'), btns);
    card.append(title, node('p', item.desc), actions);
    $('meals').append(card);
  }
}
function renderChat(s) {
  chat.replaceChildren();
  if (!s.messages.length) {
    const box = node('div', '', 'welcome');
    box.innerHTML = '<svg class="logo"><use href="#loop"/></svg><h2>今天，想聊点什么？</h2>'+
      '<p>咨询不会改动账本。记一餐可以直接选餐次，多件事一起说就用「随口记」。</p>';
    const suggestions = node('div', '', 'actions');
    for (const text of ['今天还剩多少大卡？','昨天吃了什么？','看看最近一周的体重趋势']) {
      suggestions.append(button(text, () => submitAction({kind:'consult',text})));
    }
    box.append(suggestions);
    chat.append(box);
  }
  for (const m of s.messages) {
    if (m.role !== 'user') {
      const tag = m.mode === 'eat' ? '餐食' : m.mode === 'end' ? '今日结算' :
                  m.mode === 'recall' ? '历史记录' : labels[m.mode] || '陪跑';
      chat.append(node('div',tag+'  ·  '+(m.at || ''),'time'));
    }
    if (m.tools?.length) {
      const details = node('details', '', 'time');
      details.append(node('summary','查看工具调用 · '+m.tools.length+' 次'));
      for (const tool of m.tools) {
        if (tool.tool === 'search_guideline') {
          const status = {ok:tool.via==='alias' ? '事实匹配' : '文档检索',empty:'未命中',
                          blocked:'暂停建议',unavailable:'不可用'};
          details.append(node('div','指南检索 · MCP · '+(status[tool.status] || '无结果')+' · '+tool.ms+' ms'));
        } else {
          const name = tool.tool === 'daily_history' ? '饮食与运动记录' : '体重趋势';
          details.append(node('div',name+' · 最近 '+tool.days+' 天'));
        }
      }
      chat.append(details);
    }
    chat.append(node('div',m.text,'msg '+(m.role === 'user' ? 'user' : 'bot')));
  }
  chat.scrollTop = chat.scrollHeight;
}
function paint(s) {
  state = s;
  const factor = s.unit === '斤' ? 2 : 1;
  const display = kg => Math.round(kg*factor*10)/10+' '+s.unit;
  $('week').textContent = '第 '+s.week+' 周';
  $('stamp').textContent = s.date;
  $('cur').textContent = display(s.current_kg);
  const percent = Math.round((s.progress || 0)*100);
  $('barfill').style.width = percent+'%';
  $('prog').textContent = percent+'%';
  $('remain').textContent = '目标 '+display(s.target_kg);
  $('eaten').textContent = s.eaten+' / '+s.kcal_lo+'–'+s.kcal_hi+' 大卡';
  $('left').textContent = s.remaining_lo+'–'+s.remaining_hi+' 大卡';
  $('prot').textContent = s.protein+' / '+s.protein_target+' g';
  $('weigh').textContent = s.weighs+' 次 · 每 '+s.weigh_interval+' 天';
  $('activity').textContent = '运动 '+s.minutes+' 分钟　睡眠 '+(s.sleep_h ?? '—')+' 小时';
  $('gate').classList.toggle('on', !s.profile_complete);
  $('notice').hidden = !s.paused;
  $('pending').hidden = !s.pending.length;
  $('question').textContent = '待补充 · '+s.pending.join('，');
  renderMeals(s);
  renderChat(s);
}
function choose(key, item=null) {
  if (busy) return;
  closeSide();
  if (!editing) drafts[mode] = inp.value;
  mode = key;
  editing = item;
  $('discard').hidden = !editing;
  $('error').textContent = '';
  for (const el of $('modes').children) {
    el.setAttribute('aria-pressed',String(el.dataset.mode === key));
  }
  const unit = state?.unit || '公斤';
  const meal = !!slots[key];
  const hints = {
    consult:'咨询只读，不会自动记账', quick:'可同时记录多餐、运动和睡眠',
    train:'按分钟记录，无需 AI', sleep:'同一天重复记录会更新睡眠',
    weigh:'记录当前体重',goal:'更新目标体重',recall:'查看当天的餐食明细'
  };
  $('hint').textContent = item ? '修改「'+(item.slot || '原餐次')+'」的内容' :
    meal ? '估算后记入'+labels[key] : hints[key];
  $('send').textContent = item ? '保存修改' : key==='consult' ? '发送' : key==='recall' ? '查询' : '记录';
  const fields = $('fields');
  fields.innerHTML = '';
  if (meal) {
    fields.innerHTML = '<label><input type="checkbox" id="skip"> 未进餐</label>';
    $('skip').checked = !!item?.skipped;
    $('skip').onchange = () => { inp.hidden = $('skip').checked; };
  } else if (key==='train') {
    fields.innerHTML = '<label>时长 <input id="minutes" type="number" required min="1" max="300" placeholder="30"> 分钟</label>'+
      '<label>强度 RPE <input id="rpe" type="number" min="1" max="10" required value="6"></label>';
  } else if (key==='recall') {
    fields.innerHTML = '<input type="date" aria-label="查询日期" id="date" required>';
    $('date').value = $('date').max = state.date;
  } else if (['weigh','sleep','goal'].includes(key)) {
    fields.innerHTML = '<label>'+labels[key]+' <input id="value" type="number" min="0.1" step="0.1" required> '+
      (key==='sleep' ? '小时' : unit)+'</label>';
    $('value').max = key==='sleep' ? 24 : unit==='斤' ? 600 : 300;
  }
  fields.hidden = !fields.childElementCount;
  inp.hidden = !(meal || key==='consult' || key==='quick') || !!item?.skipped;
  inp.value = item ? item.desc : drafts[key] || '';
  inp.placeholder = meal ? '写下食物和份量，例如一碗米饭、两个鸡蛋' :
    key==='quick' ? (state?.pending.length ? '补充上一条的份量或数量' : '例如早饭两个鸡蛋，午饭一碗牛肉面') :
    '问问今天的摄入、运动或体重变化…';
  if (!$('gate').classList.contains('on')) (inp.hidden ? fields.querySelector('input') : inp)?.focus();
}
for (const [key,label] of Object.entries(labels)) {
  const el = button(label, () => choose(key));
  el.dataset.mode = key;
  $('modes').append(el);
}

async function request(url, body) {
  const response = await fetch(url, body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {});
  const data = await response.json();
  if (!response.ok) {
    const detail = data.detail;
    throw new Error(typeof detail === 'string' ? detail : detail?.[0]?.msg || '请检查输入后重试。');
  }
  return data;
}
async function submitAction(body, fromForm=false) {
  if (busy || !state) return;
  busy = true;
  $('error').textContent = '';
  $('send').disabled = true;
  $('send').textContent = '处理中…';
  const oldMode = mode;
  inp.readOnly = true;
  const pendingMsg = node('div',body.text || '处理中…','msg user');
  chat.append(pendingMsg);
  chat.scrollTop = chat.scrollHeight;
  let ok = false;
  try {
    const data = await request('/api/chat',body);
    paint(data.state);
    ok = true;
  } catch (e) {
    pendingMsg.remove();
    $('error').textContent = e.message;
  } finally {
    busy = false;
    inp.readOnly = false;
    $('send').disabled = false;
    if (ok && (fromForm || (editing && editing.id === body.id))) {
      if (!editing) { inp.value=''; drafts[oldMode]=''; }
      choose(state.pending.length && oldMode==='quick' ? 'quick' : 'consult');
    } else {
      $('send').textContent = editing ? '保存修改' : mode==='consult' ? '发送' : mode==='recall' ? '查询' : '记录';
    }
  }
}
$('compose').onsubmit = e => {
  e.preventDefault();
  if (busy) return;
  const body = {kind: mode};
  if (!inp.hidden) {
    body.text = inp.value.trim();
    if (!body.text) { $('error').textContent='请先输入内容。'; return; }
  }
  if (slots[mode]) {
    body.kind = 'eat';
    body.skipped = $('skip').checked;
    if (editing) Object.assign(body,{op:'amend',id:editing.id});
    else body.slot = slots[mode];
  } else if (mode==='train') {
    body.minutes = +$('minutes').value;
    body.rpe = +$('rpe').value;
  } else if (mode==='recall') body.text = $('date').value;
  else if ($('value')) body.text = $('value').value;
  submitAction(body,true);
};
inp.onkeydown = e => {
  if (e.key==='Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!busy) $('compose').requestSubmit();
  }
};
$('overview').onclick = () => $('app').classList.add('open');
$('closeSide').onclick = closeSide;
$('discard').onclick = () => choose('consult');
$('recall').onclick = () => choose('recall');
$('settle').onclick = () => submitAction({kind:'end'});
$('resume').onclick = () => choose('quick');
$('cancel').onclick = () => submitAction({kind:'cancel'},true);
$('f_risk').onchange = function() {
  $('risknote').classList.toggle('on',this.checked);
  $('go').disabled = this.checked;
};
$('pf').onsubmit = async e => {
  e.preventDefault();
  if ($('f_risk').checked || $('go').disabled) return;
  $('go').disabled = true;
  try {
    const body = {
      height_cm:+$('f_h').value, weight_kg:+$('f_w').value, age:+$('f_a').value,
      sex:$('f_s').value, activity:$('f_act').value, days_per_week:$('f_d').value,
      workout_way:$('f_way').value, unit:$('f_u').value,
      target_kg:$('f_t').value ? +$('f_t').value : null
    };
    paint((await request('/api/profile',body)).state);
    choose('consult');
  } catch (e) { $('profileError').textContent = e.message; }
  finally { $('go').disabled = $('f_risk').checked; }
};
request('/api/state').then(s => {
  paint(s);
  choose(s.pending.length ? 'quick' : 'consult');
}).catch(e => { $('error').textContent=e.message; });
