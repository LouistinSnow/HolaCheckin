// 真实脚本 + 模拟 WebView 和站点。禁止访问网络。
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const source=file=>readFileSync(join(__dirname,'..','ui',file),'utf8');

function chatContext(api) {
    const session={active:true,section:'chat',chats:[],notices:0,badges:0};
    let serial=0;
    const ctx=vm.createContext({session,api,port:{postMessage(){}},nonce:()=>String(++serial).padStart(32,'0'),
        requireThat:assert.ok,$:()=>null,bindTabs(){},notify(){}});
    vm.runInContext(source('messages/notifications.js'),ctx);
    vm.runInContext(source('messages/chat.js'),ctx);
    return ctx;
}

test('文字、卡片、转发和商城都传 operationId，超时重试保留旧入群序号',async()=>{
    const sent=[];
    const ctx=chatContext(async(op,args)=>{
        sent.push(JSON.stringify(args.body));
        if(sent.length===1)throw Error('timeout');
        return true;
    });
    ctx.session.chats=[{id:'g',kind:1,joinedSequence:'99'}];
    await assert.rejects(ctx.deliver('send','g',{body:'hello'}),/timeout/);
    ctx.session.chats[0].joinedSequence='100';
    await ctx.deliver('send','g',{body:'hello'});
    assert.equal(sent[0],sent[1]);
    assert.equal(JSON.parse(sent[1]).expectedJoinedSequence,'99');
    await ctx.deliver('card','g',{kind:'farm.visit',data:{}});
    await ctx.deliver('forward','g',{messageId:'m',sourceConversationId:'from'});
    await ctx.deliver('checkout',null,{kind:'draw'});
    for(const row of sent.map(s=>JSON.parse(s))) {
        assert.match(row.operationId,/^[0-9a-f]{32}$/);
        assert.equal('nonce' in row,false);
    }
    assert.equal(new Set(sent.map(s=>JSON.parse(s).operationId)).size,4);
    assert.equal('expectedJoinedSequence' in JSON.parse(sent.at(-1)),false);
});

test('同一发送在途禁止重复，静音通知不挤占聊天未读',async()=>{
    let done;
    const ctx=chatContext(op=>op==='inbox'?
        {unread:5,unreadNotifications:12,conversations:[],notificationChannels:[
            {unread:'10',muted:true},{unread:'2',muted:false}]}:new Promise(resolve=>{done=resolve;}));
    const first=ctx.deliver('send','x',{body:'text'});
    await assert.rejects(ctx.deliver('send','x',{body:'text'}),/等待/);
    done(true);
    await first;
    await ctx.syncInbox();
    assert.equal(ctx.session.notices,12);
    assert.equal(ctx.session.badges-ctx.session.includedNotices,3);
});

test('最后一条消息未变化时也处理撤回，历史页和引用均清除',async()=>{
    const seen=[];
    const ctx=chatContext(async(op,args)=>{
        assert.equal(op,'recalls');
        seen.push(args.query.after);
        const revision=seen.length;
        return [{messageId:'m'+revision,revision:String(revision),body:'消息已撤回',recalledAt:'now'}];
    });
    ctx.$=id=>id==='dialog'?{open:false}:null;
    const c={id:'g',joinedSequence:'2',recallCursor:'0',recalled:new Map(),messages:[
        {id:'m1',sequence:2,body:'old',card:{secret:true},reactions:[{}]},
        {id:'m3',sequence:4,body:'new',quote:{messageId:'m1',available:true,preview:'old'}}]};
    ctx.chat=c;
    vm.runInContext('current=chat;drafts.set(chat.id,{quote:chat.messages[0]});',ctx);
    await ctx.syncRecalls(c,{recallRevision:'2',joinedSequence:'2'});
    assert.deepEqual(seen,['0','1']);
    assert.equal(c.messages[0].card,undefined);
    assert.equal(c.messages[0].reactions,undefined);
    assert.equal(c.messages[1].quote.available,false);
    assert.equal(vm.runInContext('drafts.get(chat.id).quote',ctx),null);
    c.messages.push({id:'m2',body:'old'});
    ctx.removeRecalled(c);
    assert.equal(JSON.stringify(c.messages).includes('old'),false);
    await ctx.syncRecalls(c,{recallRevision:'2',joinedSequence:'2'});
    assert.equal(seen.length,2);
});

const site='https://example.invalid/sub';
const cardPath='/api/messaging/conversations/g/cards';
const claimPath='/api/messaging/conversations/g/messages/m/red-packet/claim';
async function webSession({path=cardPath,profile='me',identity='me',token='private-csrf',amount='7',
                           kind='chat.red-packet',status=204}={}) {
    const calls=[];
    let reply;
    const ctx=vm.createContext({
        chrome:{webview:{postMessage:value=>{reply=value;}}},
        fetch:async(url,options)=>{
            assert.equal(options.mode,'same-origin');
            assert.equal(options.redirect,'error');
            assert.equal(options.credentials,'same-origin');
            calls.push({url,options});
            if(url===site+'/api/profiles/me')return {ok:true,json:async()=>({userId:profile})};
            if(url===site+'/api/session')return {ok:true,json:async()=>({userId:identity,antiforgeryToken:token})};
            return {status,headers:{get:()=>null},json:async()=>({amount})};
        }
    });
    const execute=vm.runInContext('('+source('session.js')+')',ctx);
    await execute({key:'key',expected:'me',origin:site,path,packet:true,
                   body:path===claimPath?null:{kind,operationId:'a'.repeat(32)}});
    assert.ok(reply);
    assert.doesNotMatch(JSON.stringify(reply),/private-csrf/);
    return {calls,reply};
}

test('红包收发只在同站点、同账号且具有防伪令牌时提交',async()=>{
    for(const input of [{profile:'other'},{identity:'other'},{token:''},{kind:'group.poll'},{path:'/api/fruit/cultivation'}]) {
        const {calls,reply}=await webSession(input);
        assert.equal(calls.some(c=>c.options.method),false);
        assert.equal(reply.data,undefined);
    }
    const {calls,reply}=await webSession();
    assert.equal(calls.length,3);
    assert.equal(calls[2].url,site+cardPath);
    assert.equal(calls[2].options.method,'POST');
    assert.equal(calls[2].options.headers['X-CSRF-TOKEN'],'private-csrf');
    assert.equal(reply.data,true);
    const claim=await webSession({path:claimPath,status:200});
    assert.equal(claim.calls[2].options.method,'PUT');
    assert.equal(claim.calls[2].options.body,undefined);
    assert.equal(claim.reply.data,7);
    assert.equal((await webSession({path:claimPath,status:200,amount:21})).reply.data,undefined);
    assert.equal((await webSession({status:200})).reply.data,undefined);
});
