// 用独立的消息视图替身验证查看和领取的界线，无需真实聊天记录。
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const cards = readFileSync(join(__dirname, '../ui/messages/cards.js'), 'utf8');

function fixture({sender = 'other', kind = 1, data = {}, claims = []} = {}) {
    const calls = [];
    const message = {id:'m', senderId:sender, senderName:'群友', card:{kind:'chat.red-packet',
        data:{mode:'lucky', shares:2, remainingShares:1, total:14, eligible:true, ...data}}};
    const chat = {id:'c', kind};
    let dialog;
    const node = (cls,...children) => ({
        children, isConnected:true,
        append(...next) { this.children.push(...next); },
        replaceChildren(...next) { this.children=next; },
        toString() { return this.children.flat(2).join(' '); },
    });
    const context = vm.createContext({
        el:(tag, cls, ...kids)=>node(cls,...kids), div:node, span:node, tool:()=>null, avatar:()=>null,
        session:{signed:true,me:{userId:'me'}}, group:c=>c.kind===1, self:id=>id==='me', same:c=>c===chat,
        num:String, requireThat:assert.ok,
        modal:(title,content,button,submit)=>{
            if(dialog)dialog.isConnected=false;
            dialog=Object.assign(node('',content),{button,submit});
            return dialog;
        },
        refreshItems:async()=>message,
        api:async(op, args)=>{
            calls.push(op);
            assert.equal(args.c,'c');
            assert.equal(args.m,'m');
            if(op==='claims')return claims;
            if(op==='claim') {
                Object.assign(message.card.data,{remainingShares:0,myAmount:7,eligible:false});
                return 7;
            }
            throw Error(op);
        },
    });
    vm.runInContext(cards,context);
    return {open:()=>context.openPacket(chat,message,message.card.data),dialog:()=>dialog,calls};
}

test('未领取的群成员查看进度，主动领取后自动查看名单和并列最佳', async()=>{
    const f=fixture({claims:[{name:'小禾', amount:7, mine:true, bestLuck:true},
                             {name:'小满', amount:7, bestLuck:true}]});
    await f.open();
    assert.deepEqual(f.calls,[]);
    assert.match(String(f.dialog()),/已领 1\/2 份/);
    assert.equal(f.dialog().button,'拆红包');
    await f.dialog().submit();
    assert.deepEqual(f.calls,['claim','claims']);
    assert.equal(f.dialog().button,null);
    assert.match(String(f.dialog()),/2 人已领.*14 \/ 14 果果.*小禾.*（我）.*7 果果.*小满.*7 果果/);
    assert.equal(String(f.dialog()).split('手气最佳').length-1,2);
});

test('发送人无需先领，空名单和已退回的红包都可查看',async()=>{
    const f=fixture({sender:'me',data:{remainingShares:2,refunded:true}});
    await f.open();
    assert.deepEqual(f.calls,['claims']);
    assert.equal(f.dialog().button,null);
    assert.match(String(f.dialog()),/暂时还没有人领取/);
});

test('私聊只显示本人金额，不调用群明细',async()=>{
    const f=fixture({kind:0,data:{shares:1,myAmount:5,remainingShares:0,total:5}});
    await f.open();
    assert.deepEqual(f.calls,[]);
    assert.equal(f.dialog().button,null);
    assert.match(String(f.dialog()),/领到了 5 果果/);
});
