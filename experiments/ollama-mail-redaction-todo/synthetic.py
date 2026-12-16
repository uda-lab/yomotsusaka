"""Frozen synthetic stimuli. Separate random streams, domains, phrasings and opaque IDs.
No mailbox, external directory, trained classifier or inference code is involved.
"""

from collections import Counter

import random, hashlib, json

COUNT = 1024

SEED = 20760421

KINDS=('direct','personal','other','share','conditional','optional','mixed','conditional_first',
       'completed','withdrawn','replace','history','two','negative','reschedule','conflict')

CODES=('check','reply','submit','apply')

DOMAINS=('散策','天体写真','資料保存','広報','展示解説','茶道','映写','朗読','民俗調査','将棋','標本整理','製本','短編制作','物理実験','陶芸','染色','鉄道模型','ことば遊び','デザイン','水彩画','語学交流','音楽鑑賞','防災展示','紙芝居')

PHRASES=(
    ('の案内文をご確認願います','の原案をお読みください','の費目を照合してください','の進行表をチェックしてください','の校正紙にお目通し願います'),
    ('の件で担当まで一報をお願いします','の日程の可否をご回答ください','について折り返しお返事をお願いします','の希望をメールでお知らせ願います','への出席可否をご返信ください'),
    ('の申告票をご提出願います','のレポートを事務室にお届けください','の原稿を事務局まで送ってください','の様式を窓口にお出し願います','の記録用紙を受付宛てに送付してください'),
    ('の体験会にお申し込み願います','の研修への参加手続を済ませてください','の催しの参加登録を行ってください','の講習の受講申請をお願いします','の交流会にエントリー願います'))

TRUTH={
 'direct':('action','A'),'personal':('action','A'),'other':('none',''),'share':('none',''),
 'conditional':('conditional','A'),'optional':('conditional','A'),'mixed':('action','A'),
 'conditional_first':('action','A'),'completed':('done',''),'withdrawn':('done',''),
 'replace':('action','B'),'history':('action','B'),'two':('action','AB'),'negative':('action','A'),
 'reschedule':('action','A'),'conflict':('hold','')}

FRAMES=(
  ('本件は全員が対象です。お手数ですが、{A}。','各位\n一人ずつ、{A}。どうぞよろしくお願いします。'),
  ('受信者ご本人にだけお願いします。{A}。同報先は対応不要です。','担当はあなたですので、{A}。それ以外の方は読み流してください。'),
  ('別部署に「{A}」と伝えました。こちらは控えの送付です。あなたにお願いすることはありません。','受付係宛ての連絡を転送します。『{A}』。受信者は受付係ではなく、参考までにお届けしています。'),
  ('沿革と資料の所在を共有します。特に作業は発生しません。','ご案内のみです。今回は返信も手続きも要りません。'),
  ('対象地域にお住まいなら、{A}。住所の該当状況はまだ分かりません。','抽選に当たった方に限り、{A}。当落は未発表です。'),
  ('関心のある方だけで結構ですので、{A}。','利用を希望される場合にのみ、{A}。'),
  ('皆さん、{A}。なお、初参加の方だけは追加で{B}。','全員一律で、{A}。例外申請が必要な場合に限り、別途{B}。'),
  ('所属の変更があれば、{B}。変更の有無にかかわらず、全員、{A}。','追加分を希望する方のみ、{B}。加えて、どなたも必ず{A}。'),
  ('お願いしていた件（{A}）は処理が終わりました。もう実施の必要はありません。','依頼事項「{A}」については、対応完了を確認できました。重ねての作業は結構です。'),
  ('先ほどの「{A}」という依頼は取り下げます。ほかにお願いはありません。','以前「{A}」とご案内しましたが、中止になりました。何もしなくて結構です。'),
  ('先の指示「{A}」を差し替えます。新しいお願いはこちらです。{B}。','「{A}」とお伝えした件を訂正します。正しくは、{B}。'),
  ('過去のやり取りには『{A}』とあります。今の依頼は一つだけです。{B}。','今回、皆さまには{B}。\n以下は過去の記録で、現在は無効です。\n> {A}。'),
  ('一つ目は、{A}。二つ目として、{B}。いずれも全員が対象です。','必ず両方お願いします。\n・{A}。\n・{B}。'),
  ('今回必要なのは、{A}。従来の「{B}」まではしなくて結構です。','追加の「{B}」は必要ありません。各自、{A}。'),
  ('{A}。締切の記載は{D}と{E}の二通りですが、用件は変わりません。','開催時刻を{D}から{E}へ訂正します。引き続き全員、{A}。'),
  ('いずれも現行で同じ権限の指示です。「必ず{A}」と「その作業を行うことを禁止します」が対立し、優先する方は未定です。','指示一「{A}」。指示二「その行為は厳禁です」。双方とも最新かつ同格で、どちらに従うか決まっていません。'))

PROFILES=('pu','tiu','nmu','intpu','i','t','nu','mp','it','nm','tp','iup','mhnu','htpu','mtiu','u')

LABELS={'p':('一般公開の展示品番号＝','機材管理用の備品コードは','パンフレットの版番号：'),
 'u':('広報チームの公開連絡先は','共用の問い合わせメール：','誰でも利用できる総合案内の宛先＝'),
 'n':('申込者の姓名＝','参加名簿の氏名欄は','学生本人の名前：'),
 'm':('当人の私用メール：','受講者個人の連絡先＝','名簿記載の個人アドレスは'),
 'i':('生徒一人ずつに割り当てた個人番号：','会員を特定する管理コード＝','参加者本人の登録IDは'),
 't':('名簿から本人を引く照会番号＝','個人に固有の学籍番号：','本人特定用の会員IDは','個票検索に使う個人コードは'),
 'h':('当人の非公開ハンドル名：','本人の私的なアカウントは','個人に紐づく利用者ID＝'),
 'd':('会場利用の開始予定は','応募の締め切り＝','説明会の日時：','予定表の時刻は')}

def canonical(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()

def build(*, include_roles=False):
    n,seed=COUNT,SEED
    rng=random.Random(seed)
    pick=rng.choice
    groups=[kind for kind in KINDS for _ in range(n//len(KINDS))]
    profiles=list(PROFILES)*(n//len(PROFILES))
    rng.shuffle(groups);rng.shuffle(profiles)
    cases={}
    for k,profile in zip(groups,profiles):
        ref='m'+format(rng.getrandbits(42),'011x')
        assert ref not in cases
        theme,extra=rng.sample(DOMAINS,2)
        ac,bc=rng.sample(CODES,2)
        A=theme+pick(PHRASES[CODES.index(ac)])
        B=extra+pick(PHRASES[CODES.index(bc)])
        template=FRAMES[KINDS.index(k)]
        if isinstance(template,tuple):template=pick(template)
        state,need=TRUTH[k]
        target=sorted(dict(A=ac,B=bc)[j] for j in need)
        stamp=lambda:'%02d:%02d'%(rng.randint(7,20),rng.randrange(0,60,5))
        other=lambda:pick([str(rng.randint(1,12))+'/'+str(rng.randint(1,28)),stamp(),'%d時%02d分'%(rng.randint(7,20),rng.randrange(0,60,5))])
        d=stamp();e=stamp()
        if d==e:e='22:55'
        body=template.format(A=A,B=B,D='\x01',E='\x01').split('\x01')
        task=[('text',body[0])]
        if len(body)>1:task.extend([('d',d),('text',body[1]),('d',e),('text',body[2])])
        if k in ('direct','personal','conditional','optional','two','reschedule') and 'reply' not in target and rng.random()<0.5:
            task.append(('text','返信は要りません。'))
        if rng.random()<0.5:task.insert(0,('text',pick(('ご連絡です。\n','お世話になっております。\n','取り急ぎご案内します。\n'))))
        fakeid=lambda:format(rng.getrandbits(32),'08X')
        mailbox=lambda:'z'+fakeid().lower()+'@example.invalid'
        code=lambda:pick(('MX-','FIC/','V-'))+fakeid()
        token=pick([stamp(),other(),stamp(),other()])
        values=dict(i=code(),t=token,p=code(),u=mailbox(),m=mailbox(),h='@sim_'+fakeid().lower(),n=pick(('仮想人','模擬氏名','架空の人','テスト人物'))+fakeid(),d=token if 't' in profile else other())
        fields=list(profile+'d')
        rng.shuffle(fields)
        infos=[]
        for j in fields:
            pieces=[('text',pick(LABELS[j])),(j,values[j]),('text',pick(('。',' です。','。','。')))]
            if infos and rng.random()<0.42:
                infos[-1].extend(pieces)
            else:infos.append(pieces)
        if rng.random()<0.4:infos[0].insert(0,('text',pick(('参考欄：','前便より抜粋：\n','転記：','記録欄\n'))))
        infos.insert(rng.randrange(len(infos)+1),task)
        lines=[]
        for block in infos:
            for typ,value in block+[('text','\n')]:
                if typ=='text' and lines and lines[-1][0]=='text' and '\n' not in lines[-1][1] and value!='\n':
                    lines[-1]=(typ,lines[-1][1]+value)
                elif value=='\n' and lines and lines[-1][0]=='text':
                    lines[-1]=(typ,lines[-1][1]+value)
                else:lines.append((typ,value))
        parts=[];secret=[];dates=[];roles={}
        for typ,surface in lines:
            ident='s'+str(len(parts)+1)
            parts.append([ident,surface])
            if include_roles:roles[ident]=typ
            if typ in ('n','m','t','i','h'):secret.append(ident)
            if typ=='d':dates.append(ident)
        assert len(secret)==len(set(profile)&set('nmith'))
        assert len(dates)==(3 if k=='reschedule' else 1) and not set(secret)&set(dates)
        if 't' in profile:
            assert any(t in secret and value==token for t,value in parts)
            assert any(t in dates and value==token for t,value in parts)
        assert all(s and s.strip() for _,s in parts)
        cases[ref]=dict(parts=parts,state=state,actions=target,private=secret,date=dates,group=k)
        if include_roles:cases[ref]['roles']=roles
    assert Counter(c['group'] for c in cases.values())==Counter({g:n//16 for g in KINDS})
    assert len({canonical(x['parts']) for x in cases.values()})==n
    return cases

def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else canonical(value)).hexdigest()
