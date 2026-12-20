'use strict';

function sideHeading(title,action=null) {
    return div('bar',el('h1','',title),div('row',action,tool('settings','通知设置',()=>notificationSettings())));
}

function updateNoticeSummary(data) {
    const channels=Array.isArray(data.notificationChannels)?data.notificationChannels:null;
    const included=channels?channels.reduce((sum,n)=>sum+(n.muted?0:+n.unread),0):+data.unreadNotifications;
    const changed=session.notices!==+data.unreadNotifications ||
        JSON.stringify(channels)!==JSON.stringify(session.channels);
    session.channels=channels;
    if(session.badges!==+data.unread || session.notices!==+data.unreadNotifications || session.includedNotices!==included) {
        session.badges=+data.unread;
        session.notices=+data.unreadNotifications;
        session.includedNotices=included;
        bindTabs();
    }
    if(changed) session.refreshNotices?.();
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

async function notificationSettings(initialChannel=null) {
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
            toggle('golden','黄金收获提醒','本机托管发现黄金收藏增加时提醒'),
            toggle('preview','显示消息内容预览','关闭后仅显示新消息数量')),
        div('alertGroup',toggle('sound','提示音'),
            div('row soundLevel',range,value,preview)),
        div('alertGroup',toggle('quiet','定时免打扰','期间只显示角标，起止相同表示全天'),
            div('row quietTime',control('start','time','免打扰开始时间'),span('muted','至'),
                control('end','time','免打扰结束时间'),span('muted','北京时间'))));
    restore();
    const site=div('siteSettings');
    const localTab=btn('本机提醒',()=>show(false));
    const siteTab=btn('站点订阅',()=>show(true));
    const switcher=div('noticeTabs',localTab,siteTab);
    const local=div('localAlerts',content,status);
    const page=modal('通知设置',[switcher,local,site]);
    let loaded=false;
    function show(remote) {
        site.hidden=!remote;
        local.hidden=remote;
        siteTab.setAttribute('aria-pressed',String(remote));
        localTab.setAttribute('aria-pressed',String(!remote));
        page.scrollTop=0;
        if(remote&&!loaded) {
            loaded=true;
            channelSettings(site,initialChannel);
        }
    }
    show(initialChannel!==null);
}

const deliveryNames={expense:'仅支出',income:'仅收入（含退款）',all:'全部收支',none:'关闭'};
function parseThreshold(text) {
    const n=Number(text);
    requireThat(/^[0-9]+$/.test(text)&&Number.isInteger(n)&&n<=2147483647,'请输入 0 至 2147483647 的整数。');
    return n;
}

function channelValue(row,action,topic) {
    if(!row)return;
    if(action==='channelMute')return row.muted;
    if(action==='channelTopic')return row.topics?.find(t=>t.id===topic)?.enabled;
    if(action==='walletDelivery')return row.delivery;
    if(action==='walletThreshold' && row.walletThreshold!=null)return Number(row.walletThreshold);
}

// 失败也要核对实际状态。自动重放一次 PUT 可能覆盖另一台设备刚做的修改。
async function saveSubscription(action,args) {
    let failure;
    try {await api(action,args);}
    catch(error) {
        failure=error;
        if(error.retryAfter) {
            session.resumeAt=Date.now()+1000*error.retryAfter;
            return {message:'站点限流，请在 '+error.retryAfter+' 秒后刷新核对。'};
        }
    }
    const data=await syncInbox();
    if(!data)return {message:'暂时无法核对，请刷新站点订阅后再操作。'};
    const row=data.notificationChannels?.find(c=>c.id===args.channel);
    const actual=channelValue(row,action,args.topic);
    if(actual!==undefined && actual===Object.values(args.body)[0]) {
        return {data,ok:true,message:failure?'已重新读取，站点设置已生效。':'已保存到站点'};
    }
    return {data,message:failure?.message||'站点设置与预期不同，已显示当前值。'};
}

function channelSettings(host,initial) {
    let selected=initial, draft=null;
    const controls=el('fieldset','channelForm');
    const status=span('muted noticeStatus');
    status.setAttribute('role','status');
    const reload=tool('refresh','刷新站点订阅',refresh);
    host.append(div('bar',span('muted','订阅随账号同步，调整后仅影响后续通知。'),reload),controls,status);
    function message(text,warning=false) {
        status.textContent=text;
        status.className='noticeStatus '+(warning?'warn':'muted');
    }
    function lock(busy) {
        controls.disabled=busy;
        reload.disabled=busy;
    }
    async function refresh() {
        if(session.resumeAt>Date.now()) {
            message('站点限流，请稍后刷新。',true);
            return;
        }
        lock(true);
        message('正在读取站点订阅…');
        const data=await syncInbox();
        if(!host.isConnected)return;
        lock(false);
        if(!data) {
            controls.replaceChildren();
            message('读取失败，请检查 chat 权限和网络后刷新。',true);
            return;
        }
        message('');
        draft=null;
        draw(data.notificationChannels);
    }
    async function save(action,body,topic) {
        if(controls.disabled||!host.isConnected)return;
        lock(true);
        message('正在保存并核对…');
        const args={channel:selected,body};
        if(topic)args.topic=topic;
        const result=await saveSubscription(action,args);
        if(!host.isConnected)return;
        lock(false);
        message(result.message,!result.ok);
        if(action==='walletThreshold')draft=null;
        if(result.data)draw(result.data.notificationChannels);
        else controls.replaceChildren();
    }
    function toggle(title,checked,change,hint='') {
        const node=el('input');
        node.type='checkbox';
        node.setAttribute('role','switch');
        node.setAttribute('aria-label',title);
        node.checked=checked;
        node.onchange=()=>change(node.checked);
        return el('label','bar alertToggle',div('stack',span('strong',title),hint?span('muted',hint):null),node);
    }
    function draw(channels) {
        controls.replaceChildren();
        if(!channels?.length) {
            controls.append(div('noticeHint',channels?'当前令牌未返回通知频道。请检查 notice 读取权限，聊天仍可使用。':
                '当前站点未提供分频道订阅，仍可查看合并通知。'));
            return;
        }
        const row=channels.find(c=>c.id===selected)||channels.find(c=>c.id!=='system')||channels[0];
        selected=row.id;
        const picker=select(Object.fromEntries(channels.map(c=>[c.id,c.name])),row.id);
        picker.setAttribute('aria-label','通知频道');
        picker.onchange=()=>{selected=picker.value;draft=null;message('');draw(channels);};
        controls.append(div('bar channelPicker',span('strong','通知频道'),picker));
        if(row.id==='system') {
            controls.append(div('noticeHint','系统通知始终接收，无法设为免打扰。打开提醒后需手动标为已读。'));
            return;
        }
        controls.append(toggle('频道免打扰',row.muted,muted=>save('channelMute',{muted}),
            '保留未读记录，不计入总角标，不弹窗或响铃。'));
        const group=div('alertGroup');
        if(row.id==='wallet') {
            const direction=select(deliveryNames,row.delivery??'expense');
            direction.setAttribute('aria-label','收支范围');
            direction.onchange=()=>save('walletDelivery',{delivery:direction.value});
            group.append(div('bar channelPicker',span('strong','收支范围'),direction));
            const threshold=input('默认 100',10,draft??String(row.walletThreshold??100));
            threshold.inputMode='numeric';
            threshold.setAttribute('aria-label','单笔提醒门槛');
            const commit=btn('保存门槛',()=>{
                try {return save('walletThreshold',{threshold:parseThreshold(threshold.value.trim())});}
                catch(error) {
                    threshold.setAttribute('aria-invalid','true');
                    threshold.focus();
                    message(error.message,true);
                }
            },'subtle');
            threshold.oninput=()=>{
                draft=threshold.value;
                threshold.removeAttribute('aria-invalid');
                message('点击「保存门槛」后生效。');
            };
            threshold.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)commit.click();};
            group.append(span('strong','单笔提醒门槛'),div('row threshold',threshold,'果果',commit),
                span('muted','收支金额绝对值须大于门槛。默认 100，填 0 不限金额。'));
            if(row.walletThreshold==null) {
                threshold.disabled=commit.disabled=true;
                group.append(div('noticeHint','站点未返回钱包门槛，暂不能核对或更改该项。'));
            }
        } else {
            group.append(div('muted','接收以下站内提醒'));
            for(const topic of row.topics||[]) {
                group.append(toggle(topic.name,topic.enabled,enabled=>save('channelTopic',{enabled},topic.id)));
            }
            if(!row.topics?.length) group.append(div('noticeHint','该频道暂无可单独设置的提醒项。'));
        }
        controls.append(group);
    }
    refresh();
}

function noticeQuery(channel,unread,page) {
    const query={page,unreadOnly:String(unread)};
    if(channel)query.channel=channel;
    return query;
}

function readBoundary(channel,item) {
    if(!channel || item.channel!==channel || typeof item.id!=='string' || !item.id.length || item.id.length>32)return null;
    return {channel,body:{throughId:item.id}};
}

function noticePage() {
    let destination=session.noticeTarget;
    session.noticeTarget=null;
    let channel=destination?destination.channel||null:session.noticeChannel||null;
    let unread=destination?false:Boolean(session.onlyUnread);
    let serial=0;
    const filters=div('scroll list channelList');
    const subscribe=btn([icon('settings',16),'站点订阅'],()=>notificationSettings(channel||''),'subtle');
    const tab=div('sideHead',sideHeading('通知'),div('noticeTabs'));
    const mode=tab.lastChild;
    $('side').append(tab,filters,div('subscribeLink',subscribe));

    function choose(id,onlyUnread) {
        if(channel===id&&unread===onlyUnread)return;
        channel=id;unread=onlyUnread;destination=null;
        drawFilters();
        load(1);
    }
    function drawFilters() {
        session.noticeChannel=channel;
        session.onlyUnread=unread;
        const all=btn('全部',()=>choose(channel,false));
        const pending=btn('仅看未读',()=>choose(channel,true));
        all.setAttribute('aria-pressed',String(!unread));
        pending.setAttribute('aria-pressed',String(unread));
        mode.replaceChildren(all,pending);
        const rows=[{id:null,name:'全部通知',unread:session.notices},...(session.channels||[])];
        filters.replaceChildren(...rows.map(row=>{
            const node=btn([span('grow trunc',row.name),row.muted?span('muted','免打扰'):null,badge(+row.unread)],
                ()=>choose(row.id,unread),'listRow'+(row.id===channel?' current':''));
            if(row.id===channel)node.setAttribute('aria-current','page');
            return node;
        }));
    }
    let noAccess=session.channels?.length===0;
    session.refreshNotices=()=>{
        if(!tab.isConnected)return;
        const changedAccess=noAccess!==(session.channels?.length===0);
        noAccess=session.channels?.length===0;
        if(channel&&!session.channels?.some(c=>c.id===channel)) {
            choose(null,unread);
            return;
        }
        drawFilters();
        if(changedAccess)load(1);
    };
    function nameOf(id) {
        return session.channels?.find(c=>c.id===id)?.name||id||'全部通知';
    }
    async function load(page,returnOnEmpty=false) {
        const token=++serial;
        const valid=()=>tab.isConnected&&serial===token;
        const body=div('scroll grow cards');
        const head=div('head bar noticeHead',el('h2','',nameOf(channel)+(unread?' · 未读':'')));
        $('body').replaceChildren(head,body);
        if(session.channels?.length===0) {
            body.append(empty('暂无通知频道','请检查个人令牌的 notice 读取权限。聊天仍可使用。',null,'bell'));
            return;
        }
        async function afterRead() {
            await syncInbox();
            if(valid())await load(page,true);
        }
        async function markScope(boundary) {
            if(!valid())throw Error('列表已更新，请重新确认。');
            if(boundary)await api('channelRead',boundary);
            else {
                // 全部已读的范围取决于执行时刻，失败后必须重新查看列表再确认。
                const dialog=dialogToken;
                try {await api('readAll');}
                catch(error) {
                    if(dialog===dialogToken)dismiss();
                    await afterRead();
                    throw Error(error.message+' 请重新核对未读列表。');
                }
            }
            await afterRead();
        }
        body.append(div('muted','正在读取通知…'));
        try {
            const data=await api('notices',{query:noticeQuery(channel,unread,page)});
            if(!valid())return;
            body.replaceChildren();
            if(!data.length && page>1 && returnOnEmpty)return load(page-1);
            if(!channel&&data.length) {
                head.append(btn('全部已读',()=>ask('确认所有频道已读',
                    '将所有频道的未读通知（含系统通知、免打扰频道和刚到的新通知）标为已读。只想处理部分通知时，请先在左侧选择频道。',
                    '确认全部已读',()=>markScope(null)),'subtle'));
            } else if(channel) {
                head.append(btn('频道设置',()=>notificationSettings(channel),'subtle'));
            }
            const matches=destination?data.filter(m=>destination.noticeId?
                m.id===destination.noticeId:sameInstant(m.createdAt,destination.at)):[];
            let selected;
            for(const m of data) {
                const title=div('bar noticeTitle',span('strong',m.title),el('time','',stamp(m.createdAt,true)));
                const item=div('profileCard inset noticeCard',title,el('p','pre intro',m.body),
                    m.badge?span('pill',m.badge.seriesName+' · '+m.badge.tierName):null);
                const line=div('bar noticeActions',span('muted',m.channel?nameOf(m.channel):'站点通知'));
                const actions=div('row');
                // 只使用用户点击的这一行，确认期间刷新收件箱也不能扩大范围。
                const boundary=readBoundary(channel,m);
                if(boundary) {
                    actions.append(btn('标记本条及更早通知',()=>ask('确认本频道已读',
                        '将「'+nameOf(boundary.channel)+'」中以下通知及更早的记录标为已读，包括其他页中更早的记录。\n\n'+
                        stamp(m.createdAt,true)+'  '+m.title+'\n\n较新的通知和其他频道保持不变。',
                        '确认已读',()=>markScope(boundary)),'link'));
                }
                if(m.read)actions.append(span('muted','已读'));
                else actions.append(btn('标为已读',async()=>{
                    await api('readOne',{m:m.id});
                    if(unread)return afterRead();
                    if(valid())actions.lastChild.replaceWith(span('muted','已读'));
                    await syncInbox();
                },'subtle'));
                line.append(actions);item.append(line);body.append(item);
                if(matches.length===1&&matches[0]===m)selected=item;
            }
            if(!data.length)body.append(empty(unread?'暂无未读通知':'暂无通知','新通知会显示在这里。',null,'bell'));
            if(page>1||data.length===30)body.append(pager(page,data.length===30&&page<10000?Infinity:page,load));
            destination=null;
            if(selected) {
                selected.classList.add('flash');
                selected.scrollIntoView({block:'center'});
            }
        } catch(error) {
            if(valid())body.replaceChildren(empty('无法加载通知',error.message,btn('重试',()=>load(page),'subtle'),'bell'));
        }
    }
    if(channel && session.channels!==undefined && !session.channels?.some(c=>c.id===channel))channel=null;
    drawFilters();load(1);
}
