// 使用与 WebView 相同的消息脚本，所有请求均走内存桩。
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');

function harness(api=()=>{}) {
    const session={active:true,section:'notices',chats:[],notices:0,badges:0};
    const context=vm.createContext({api,session,port:{postMessage(){}},bindTabs(){},notify(){},
        $:()=>null,requireThat:assert.ok});
    for(const file of ['notifications.js','chat.js']) {
        vm.runInContext(fs.readFileSync(path.join(__dirname,'../ui/messages',file),'utf8'),context);
    }
    return context;
}

const inbox=rows=>({conversations:[],notificationChannels:rows,
    unreadNotifications:rows.reduce((n,r)=>n+Number(r.unread||0),0),
    unread:3+rows.reduce((n,r)=>n+(r.muted?0:Number(r.unread||0)),0)});
const json=value=>JSON.parse(JSON.stringify(value));

test('按服务端频道筛选，合并列表省略 channel，旧站点保留合计',()=>{
    const c=harness();
    assert.deepEqual(json(c.noticeQuery(null,false,1)),{page:1,unreadOnly:'false'});
    assert.deepEqual(json(c.noticeQuery('GameA',true,3)),{page:3,unreadOnly:'true',channel:'GameA'});
    c.updateNoticeSummary(inbox([{id:'GameA',muted:true,unread:'7'},{id:'system',unread:1}]));
    assert.deepEqual([c.session.badges,c.session.notices,c.session.includedNotices],[4,8,1]);
    c.updateNoticeSummary({unread:5,unreadNotifications:2});
    assert.equal(c.session.channels,null);
    assert.equal(c.session.includedNotices,2);
    c.updateNoticeSummary(inbox([]));
    assert.equal(c.session.channels.length,0);
    assert.equal(c.session.notices,0);
    assert.equal(c.session.badges,3);
});

test('旧记录的频道和编号固定，后来的摘要不能扩大范围，禁止凭标题猜测',()=>{
    const c=harness();
    const old={channel:'farm',id:' XyZ ',sourceApplication:'wallet'};
    const pinned=c.readBoundary('farm',old);
    c.updateNoticeSummary(inbox([{id:'farm',latest:{id:'NEXT'},unread:2}]));
    assert.deepEqual(json(pinned),{channel:'farm',body:{throughId:' XyZ '}});
    for(const item of [{id:'x'},{...old,channel:'wallet'},{...old,id:''},{...old,id:'x'.repeat(33)}]) {
        assert.equal(c.readBoundary('farm',item),null);
    }
    assert.equal(c.readBoundary(null,old),null);
});

test('钱包阈值接受整数字符串和 0，拒绝小数、指数和越界，缺失时不代填已生效状态',()=>{
    const c=harness();
    for(const n of ['0','100','2147483647'])assert.equal(c.parseThreshold(n),+n);
    for(const text of ['','-1','1.0','1e3','2147483648','x'])assert.throws(()=>c.parseThreshold(text));
    assert.equal(c.channelValue({walletThreshold:'100'},'walletThreshold'),100);
    assert.equal(c.channelValue({},'walletThreshold'),undefined);
    assert.equal(c.channelValue({walletThreshold:null},'walletThreshold'),undefined);
});

test('写入超时先取新收件箱核对原频道和同名提醒项，禁止重复写入',async()=>{
    for(const [action,args,row] of [
        ['channelTopic',{channel:'farm',topic:'badges',body:{enabled:false}},{topics:[{id:'badges',enabled:false}]}],
        ['channelMute',{channel:'farm',body:{muted:true}},{muted:true}],
        ['walletDelivery',{channel:'wallet',body:{delivery:'none'}},{delivery:'none'}],
        ['walletThreshold',{channel:'wallet',body:{threshold:0}},{walletThreshold:'0'}]
    ]){
        const calls=[];
        const c=harness(async op=>{
            calls.push(op);
            if(op!=='inbox')throw Error('超时');
            return inbox([{id:'fishing',topics:[{id:'badges',enabled:true}]},{id:args.channel,...row}]);
        });
        const result=await c.saveSubscription(action,args);
        assert.equal(result.ok,true);
        assert.deepEqual(calls,[action,'inbox']);
    }
});

test('读取失败、状态不符或被限流时不显示保存成功，不自动重试写入',async()=>{
    for(const cause of ['network','different','rate']) {
        const calls=[];
        const c=harness(async op=>{
            calls.push(op);
            if(op!=='inbox')throw Object.assign(Error('站点拒绝'),{retryAfter:cause==='rate'?10:0});
            if(cause==='network')throw Error('暂时离线');
            return inbox([{id:'farm',muted:false}]);
        });
        const result=await c.saveSubscription('channelMute',{channel:'farm',body:{muted:true}});
        assert.ok(!result.ok&&result.message);
        assert.deepEqual(calls,cause==='rate'?['channelMute']:['channelMute','inbox']);
        assert.equal(Boolean(result.data),cause==='different');
        if(cause==='rate')assert.ok(c.session.resumeAt>Date.now());
    }
});

test('已有同步在途时，写回核对等待新读取，多个请求合用一次新读取',async()=>{
    let finish, count=0;
    const c=harness(op=>{
        if(op==='channelMute')return true;
        if(++count===1)return new Promise(resolve=>{finish=resolve;});
        return inbox([{id:'farm',muted:true}]);
    });
    const old=c.syncInbox();
    const save=c.saveSubscription('channelMute',{channel:'farm',body:{muted:true}});
    const next=c.syncInbox();
    await Promise.resolve();
    finish(inbox([{id:'farm',muted:false}]));
    const [,result,data]=await Promise.all([old,save,next]);
    assert.equal(result.ok,true);
    assert.equal(data.notificationChannels[0].muted,true);
    assert.equal(c.session.channels[0].muted,true);
    assert.equal(count,2);
});
