'use strict';

function sideHeading(title,action=null) {
    return div('bar',el('h1','',title),div('row',action,tool('settings','通知设置',notificationSettings)));
}

// 收件箱摘要只提供更新时间。详情返回 UTC 时间时允许不同的时区表示。
const sameInstant=(a,b)=>Boolean(a && b && (a===b || Date.parse(a)===Date.parse(b)));
function visitNotification(target) {
    if($('dialog').open) dismiss();
    if(target.chat) {
        openChat(target.chat,null,target);
    } else {
        session.noticeTarget=target;
        section('notices',true);
    }
}

async function notificationSettings() {
    const rev=dialogToken;
    let saved=await api('notificationSettings');
    if(rev!==dialogToken || !session.active) return;
    const fields={};
    const status=span('muted savedHint','更改自动保存到本机');
    status.setAttribute('role','status');
    const value=el('output','green');
    const preview=btn([icon('audio',16),'试听'],()=>api('testSound',{volume:+fields.volume.value}),'subtle');

    function control(key,type,title) {
        const node=fields[key]=el('input');
        node.type=type;
        node.setAttribute('aria-label',title);
        if(type==='checkbox') node.setAttribute('role','switch');
        node.onchange=save;
        return node;
    }
    function toggle(key,title,hint='') {
        return el('label','bar alertToggle',div('stack',span('strong',title),hint?span('muted',hint):null),
            control(key,'checkbox',title));
    }
    function render() {
        const on=fields.enabled.checked;
        for(const [key,node] of Object.entries(fields)) {
            node.disabled=key!=='enabled' && !on;
        }
        fields.volume.disabled=!on || !fields.sound.checked;
        preview.disabled=fields.volume.disabled || +fields.volume.value===0;
        value.textContent=fields.volume.value+'%';
        fields.start.disabled=fields.end.disabled=!on || !fields.quiet.checked;
    }
    function restore() {
        for(const [key,node] of Object.entries(fields)) {
            if(node.type==='checkbox') node.checked=saved[key];
            else node.value=saved[key];
        }
        render();
    }
    let sequence=0;
    async function save() {
        const version=++sequence;
        render();
        const values={};
        for(const [key,node] of Object.entries(fields)) {
            values[key]=node.type==='checkbox'?node.checked:node.type==='range'?+node.value:node.value;
        }
        try {
            requireThat(values.start && values.end,'请填写完整的免打扰时段。');
            status.textContent='正在保存…';
            saved=await api('notificationSettings',{values});
            if(version===sequence) status.textContent='已保存到本机';
        } catch(e) {
            if(version!==sequence) return;
            restore();
            status.textContent='更改未保存';
            fail(e);
        }
    }

    const range=control('volume','range','提示音音量');
    range.min=0;range.max=100;range.oninput=render;
    const content=div('alertSettings',
        toggle('enabled','接收消息通知','关闭后仍显示未读角标'),
        div('alertGroup',
            toggle('popup','应用内弹窗','前台显示 5 秒，点击打开消息'),
            toggle('desktop','允许桌面通知','后台或最小化时由 Windows 显示'),
            toggle('preview','显示消息内容预览','关闭后仅显示新消息数量')),
        div('alertGroup',toggle('sound','提示音'),
            div('row soundLevel',range,value,preview)),
        div('alertGroup',toggle('quiet','定时免打扰','期间只显示角标，起止相同表示全天'),
            div('row quietTime',control('start','time','免打扰开始时间'),span('muted','至'),
                control('end','time','免打扰结束时间'),span('muted','北京时间'))));
    restore();
    modal(['通知设置',status],content);
}
