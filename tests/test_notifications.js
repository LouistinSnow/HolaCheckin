// 不连接站点，验证通知设置只通过本机消息管道保存和试听。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const code = fs.readFileSync(path.join(__dirname,'../ui/messages/notifications.js'),'utf8');

function fixture() {
    const saved={enabled:true,popup:true,desktop:false,sound:true,volume:50,preview:true,
        quiet:false,start:'22:00',end:'08:00'};
    const inputs={}, calls=[], errors=[];
    const node=()=>({setAttribute(key,value){if(key==='aria-label')inputs[value]=this;}});
    const context=vm.createContext({
        session:{active:true}, dialogToken:1, modal:node, div:node, span:node, icon:node, el:node,
        btn:(label,fn)=>{const button={...node(),click:fn};if(Array.isArray(label))inputs['试听']=button;return button;},
        requireThat:assert.ok, fail:e=>errors.push(e.message),
        api:async(action,args={})=>{
            calls.push(action);
            if(action==='testSound')return args.volume;
            assert.equal(action,'notificationSettings');
            if(args.values)Object.assign(saved,args.values);
            return {...saved};
        },
        $:()=>({open:false}),
        openChat:(id,focus,destination)=>calls.push([id,focus,destination]),
        section:(key,refresh)=>calls.push([key,refresh])
    });
    vm.runInContext(code,context);
    return {context,inputs,calls,errors,saved};
}

test('音量、桌面授权和定时免打扰独立生效，关闭总开关保留子项',async()=>{
    const {context,inputs,saved,calls}=fixture();
    await context.notificationSettings();
    const desktop=inputs['允许桌面通知'], start=inputs['免打扰开始时间'];
    assert.equal(desktop.checked,false);
    assert.equal(start.disabled,true);
    desktop.checked=true;
    await desktop.onchange();
    assert.equal(saved.desktop,true);
    inputs['定时免打扰'].checked=true;
    await inputs['定时免打扰'].onchange();
    assert.equal(start.disabled,false);
    inputs['提示音音量'].value='37';
    await inputs['提示音音量'].onchange();
    assert.equal(saved.volume,37);
    assert.equal(await inputs['试听'].click(),37);
    assert.equal(calls.at(-1),'testSound');
    inputs['接收消息通知'].checked=false;
    await inputs['接收消息通知'].onchange();
    assert.equal(inputs['试听'].disabled,true);
    assert.equal(desktop.disabled,true);
    assert.equal(saved.desktop,true);
    assert.equal(saved.enabled,false);
});

test('时段不完整或写入失败时恢复上次设置', async()=>{
    const {context,inputs,calls,errors}=fixture();
    await context.notificationSettings();
    inputs['定时免打扰'].checked=true;
    await inputs['定时免打扰'].onchange();
    const start=inputs['免打扰开始时间'];
    start.value='';
    await start.onchange();
    assert.equal(start.value,'22:00');
    assert.equal(calls.length,2);
    context.api=async()=>{throw Error('未保存');};
    inputs['允许桌面通知'].checked=true;
    await inputs['允许桌面通知'].onchange();
    assert.equal(inputs['允许桌面通知'].checked,false);
    assert.equal(errors.at(-1),'未保存');
});

test('提醒点击只打开目标会话或系统通知',()=>{
    const {context,calls}=fixture();
    const chat={chat:'chat1',at:'2026-12-18T09:18:02Z'},notice={chat:null,at:'2026-12-18T09:18:03Z'};
    context.visitNotification(chat);
    context.visitNotification(notice);
    assert.deepEqual(calls,[['chat1',null,chat],['notices',true]]);
    assert.equal(context.session.noticeTarget,notice);
});
