"""Synthetic mail predictor. Only inputs are the Ollama client and a batch of fragment pairs.
The scorer, truth labels, split names and generators are deliberately absent.
"""
import re
import unicodedata

def enum(items):
    return dict(type="string", enum=items)

def obj(fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)

def sch(fields, keys):
    return obj({key: obj(fields(key)) for key in keys})


# Privacy candidates and their local context

def norm(v):return unicodedata.normalize('NFKC',v).strip()

def possible_value(surface,left):
    v=norm(surface)
    if not v or re.search(r'[、。！？!?\n\r「」『』]',v):return False
    if re.search(r'[はがをでのへも:=]$',v):return False
    if re.search(r'[0-9@_+\-/]|[a-zA-Z]{3}',v):return True
    return bool(re.search(r'(氏名|名前|姓名|登録者|宛名|名義|連絡先|住所|ID|番号|氏名欄|アカウント|コード)[^。\n]{0,8}$',norm(left)))

def fields(parts):
    head=''
    result={}
    for ident,surface in parts:
        if possible_value(surface,head):
            context=re.split(r'[。！？\n、]',head)[-1].strip()[-60:]
            result[ident]=context+'【'+surface+'】'
        head=(head+surface)[-200:]
    return result
FIELD_PROMPT="""文脈【値】という形で各メールの項目が並ぶ。各項目の用途を、【】内の文字の見た目ではなく、左側で示された意味で判定する。
個人 = 一人の人物に関する氏名、私用アドレス、個人アカウント、名簿や個票に結び付く識別情報。日付や時刻と同じ文字でも、人を検索・区別する番号なら必ず個人。
一般 = 公開窓口や組織の共通アドレス、物品・資料の管理番号など、人を特定しないもの。
日時 = 実際の日時・期限など。例えば、受付締切【8:20】は日時、登録者ID【8:20】は個人。同じ文字でも各項目を独立に判定。"""

def classify_masks(c,chunk):
    v={k:fields(x['parts']) for k,x in chunk.items()}
    categories=['個人','一般','日時']
    spec=lambda k:{t:enum(categories) for t in v[k]}
    result=c.ask(FIELD_PROMPT,sch(spec,list(v)),v)
    output={}
    for k in v:
        labels=result.get(k,{})
        if isinstance(labels,dict) and set(labels)==set(v[k]) and all(z in categories for z in labels.values()):
            output[k]=dict(private=[t for t,z in labels.items() if z=='個人'])
    return output

# Explicit personal identifier roles override a time-like surface form
PERSON=re.compile(r'個人|本人|当人|個票|名簿|一人(?:ずつ|ごと)|人別|人を特定|学籍|学生|生徒|会員|社員|従業員|職員|患者|顧客|利用者|参加者|受講者|登録者|応募者|申込者|ユーザ|住民')
IDENTIFIER=re.compile(r'番号|識別(?:子|符号)?|コード|id\b|id(?=[^a-z])|アカウント|ハンドル|管理符号|個人キー',re.I)
NONPERSONAL=re.compile(r'(?:公開用|共用|共同|組織|代表|グループ|共通|資料|版|備品|施設|設備|機材)(?:の|管理)?(?:番号|識別子|コード|id|アカウント)',re.I)

def mandatory_ids(parts):
    ids=set()
    for key,item in fields(parts).items():
        left=norm(item.partition('【')[0])
        if PERSON.search(left) and IDENTIFIER.search(left) and not NONPERSONAL.search(left):
            ids.add(key)
    return ids

def ensure_ids(x,result):
    if not isinstance(result,dict) or not isinstance(result.get('private'),list):return result
    masked=set(result['private'])|mandatory_ids(x['parts'])
    return dict(result,private=sorted(masked))

# Classify each action independently before applying precedence
SYSTEM="""各メールを別々に読み、最新の有効な依頼を、行為別に分類する。受信者本人の視点で考える。
確認 = 資料の内容を読む、確認・点検・照合すること。
返答 = 質問への回答、返信、可否を伝える、一報、希望などの連絡。
提出 = 書類やデータを提出する、所定の相手に届ける、送付すること。
参加 = 催しや講習への申込・登録・申請・参加手続。
各行為について、本人または全員（各自・皆さま）への依頼なら「必須」、希望者など一部に限る依頼で受信者の該当不明なら「条件付」、それ以外は「なし」。同じ行為なら必須を優先。複数の指示の条件を混同しない。例えば、全員の提出と変更者だけの返答なら、提出は必須、返答は条件付。返信不要は返答だけに適用する。古い引用、他人宛、不要と書かれた行為は「なし」。
経緯は原則「通常」。以前の依頼が処理済み・取り消されたら「完了取消」。訂正後に新しい依頼があるなら「通常」。重大な矛盾が解消できない場合のみ「競合」。日付や時刻だけの違いは常に無視する。"""
TYPES={'確認':'check','返答':'reply','提出':'submit','参加':'apply'}
ROLE=['なし','必須','条件付']
STATUS=['通常','完了取消','競合']
SPEC={**{t:enum(ROLE) for t in TYPES},'経緯':enum(STATUS)}

def reduce_roles(z):
    if not isinstance(z,dict) or set(z)!=set(SPEC) or z['経緯'] not in STATUS or any(z[t] not in ROLE for t in TYPES):return {}
    chosen=lambda role:sorted(code for t,code in TYPES.items() if z[t]==role)
    unconditional=chosen('必須')
    contingent=chosen('条件付')
    if z['経緯']=='競合':return dict(state='hold',actions=[])
    if unconditional:return dict(state='action',actions=unconditional)
    if contingent:return dict(state='conditional',actions=contingent)
    return dict(state='done' if z['経緯']=='完了取消' else 'none',actions=[])

# Omit standalone value fields from the task view

def body(x):
    parts=x['parts']
    candidates=set(fields(parts))
    marked=''.join('〈値〉' if ident in candidates else surface for ident,surface in parts)
    kept=[]
    for line in marked.splitlines():
        text=[]
        for clause in re.split(r'(?<=[。！？])',line):
            if re.search(r'〈値〉\s*(?:です|となります|でした)?\s*[。]?\s*$',clause) and not re.search(r'願|くださ|下さい|依頼|取り消|取消|必ず|不要|中止|完了|禁止|撤回|要請',clause):
                continue
            text.append(clause)
        line=''.join(text).strip()
        if re.fullmatch(r'.{0,15}(?:抜粋|転記|参考欄|記録欄|引用)[：:]?',line):continue
        if line:kept.append(line)
    return '\n'.join(kept) or marked

def clean_tasks(c,chunk):
    v={k:body(x) for k,x in chunk.items()}
    labels=c.ask(SYSTEM,sch(lambda k:SPEC,list(v)),v)
    return {k:reduce_roles(labels.get(k)) for k in v}

# Link actions to overt Japanese requests
VERB={
 'reply':r'返信|回答|応答|返[信答事]|一報|返[しす]|知らせ|連絡|伝え|申し出',
 'submit':r'提出|送[付信]|送[っりる]|持参|届け|手渡|差し出|お出し|[にへ]出し|納[入め]|アップロード',
 'check':r'確認|点検|照合|確かめ|チェック|読み|読ん|目(?:を)?通|閲覧|精査|検証|校閲|検分|見直|参照',
 'apply':r'申[し込]*込|申し込|申しこ|申請|エントリ|登録|応募|参加手続|受講手続|入会手続'}
END=re.compile(r'ください|下さい|願(?:い(?:し|いたし)?|え)ます|願[い]致します|願います|いただけま(?:す|せん)か|なさってください')

def clauses(text):
    found=[]
    for m in re.finditer(r'[^。！？!?\n]+',norm(text)):
        segment=m.group()
        p=0
        for end in END.finditer(segment):
            prefix=segment[p:end.start()]
            hits=[(v.end(),v.start(),code) for code,pattern in VERB.items() for v in re.finditer(pattern,prefix)]
            if hits:
                _,_,code=max(hits)
                found.append((code,segment[p:end.end()],segment[end.end():],m.start()+p,m.start()+end.end()))
            p=end.end()
    return found
COMBINE=re.compile(r'両方|いずれも|それぞれ|[二2]つ|[二2]点|ふたつ|続いて|また[、,]|併せて|あわせて|さらに|加えて|その[後次]|それから|まず|次に|これに加え')
LIMIT=re.compile(r'条件|希望者|場合|のみ|だけ|限[りるっ]|なら|該当|不要|免除|取り消|取消|修正|変更|訂正|旧|引用|以前|前回|拒否|撤回|結構|過去|終了|取[り]?下|禁止|完了|中止|任意|不要|しなく|いりません|要りません|なくて')

def overt(text,result):
    if result.get('state') not in ('action','conditional'):return result
    requests=clauses(text)
    actions=sorted(set(v[0] for v in requests))
    if len(requests)==1:
        return dict(result,actions=actions)
    if len(requests)>1 and COMBINE.search(text):
        # An opt-out from replying has no effect on a pair of unrelated duties.
        scope=text
        if 'reply' not in actions:
            scope=re.sub(r'(?:ご)?返信[はも]?(?:不要|要りません|いりません)(?:です)?[。]?','',scope)
        if not LIMIT.search(scope):
            return dict(result,actions=actions)
    return result

# Conditional tasks require an eligibility restriction
CONDITION=re.compile(
    r'場合|なら(?:ば)?|もしも?|とき(?:に|は|だけ|のみ)|時に限|でしたら|したら|あったら|れば|に限[りるっ]|限って|のみ対象|該当|条件を満たす|任意|限定|'
    r'(?:(?:者|人|方|かた|世帯|チーム|部門|班|対象|会員|担当|在籍中|希望|学生|教員|職員|新入生)(?:に|へ|で)?(?:だけ|のみ))|'
    r'(?:希望|予定|関心|興味|参加|利用|申請|該当|登録|変更|必要|不備|心当たり|欠席|未提出|未完了|未回答|初回|初めて|抽選|当選|対象|経験|在住|有資格|志望)[^。!?！？\n、]{0,13}(?:者|方|かた|人|会員|向け)|'
    r'ご希望(?:に応じ|でしたら|であれ)|該当の有無|選択制|任意参加|お望み|よろしければ|ご都合が(?:良|よ)|次第で')

def conditional_evidence(b):
    return bool(CONDITION.search(norm(b)))

def require_condition(text,result):
    if result.get('state')=='conditional' and not conditional_evidence(text):
        return dict(result,state='action')
    return result

# Remove unsupported extra actions

def trim_extras(text,result):
    if not isinstance(result,dict) or result.get('state') not in ('action','conditional'):return result
    predicted=result.get('actions',[])
    if len(predicted)<=1:return result
    requests=clauses(text)
    if len(requests)<2 or len(requests)!=len(END.findall(norm(text))):return result
    supported={item[0] for item in requests}
    subset=[x for x in predicted if x in supported]
    if subset and len(subset)<len(predicted):return dict(result,actions=subset)
    return result

# Distinguish universal and optional clauses
ALL=re.compile(r'全員|各自|各位|皆(?:さま|さん|様)|一人(?:ずつ|ひとり)|すべての(?:受信者|方)|全ての(?:受信者|方)|どなたも|誰もが|一律|無条件|(?:に|を)かかわらず|問わず')
OTHER_CONTEXT=re.compile(r'過去|以前|変更前|旧(?:版|指示|依頼)|引用|訂正|撤回|中止|差し替|取消|取り消|無効|免除|禁止|不要|未定の指示|処理済|完了')

def audience(text,result):
    if not isinstance(result,dict) or result.get('state') not in ('action','conditional'):return result
    requests=clauses(text)
    if len(requests)<2 or OTHER_CONTEXT.search(text):return result
    required=set()
    optional=set()
    for code,clause,tail,start,end in requests:
        if ALL.search(clause) and not conditional_evidence(clause):
            required.add(code)
        elif conditional_evidence(clause) and not ALL.search(clause):
            optional.add(code)
        else:return result
    if required and optional:
        return dict(result,state='action',actions=sorted(required))
    return result

# Check the basis for conflict or prior completion
BAN=re.compile(r'禁止|厳禁|てはいけ(?:ません|ない)|てはなら(?:ない|ず|ぬ)|(?:行わ|し|実施し)ないで(?:ください|下さい)|一切認められません')
TIE=re.compile(r'同(?:じ|一の)?(?:優先度|順位|権限|効力|立場|強さ|格)|同等|同列|同時に有効|同格|矛盾|両立でき|対立|相反')
UNRESOLVED=re.compile(r'(?:優先|どれ|どちら|いずれ|選べ|判断|解消|決め|決ま)[^。\n]{0,26}(?:ない|なく|不明|未定|未決|ません|られず|未解決|できず)|未解決|決めかね|調整がつかず')
CLOSED=re.compile(r'完了|済(?:み|ん|ま|です)|終(?:了|え|わ)|取消|取り消|取下|取り下|中止|撤回|白紙|キャンセル|不要にな|無効にし|解消済|対応いただき|受領済')
EXCLUDED=re.compile(r'他の(?:方|人|部署|班)|別(?:の)?(?:宛先|部署|部門|班|担当)|向けの(?:指示|依頼|連絡)|対象外|参考(?:まで|共有|送付|用)|共有のみ|回覧|対応不要|依頼.*ありません|(?:受信者|あなた)[^。\n]{0,24}(?:ではな|ではあり|関係な|だけです|控え|不要)')

def conflict(text,result):
    if not isinstance(result,dict) or 'state' not in result:return result
    # Neither an uncertain deadline nor duplicate calendar entries constitute a prohibition.
    if BAN.search(text) and TIE.search(text) and UNRESOLVED.search(text) and clauses(text):
        return dict(result,state='hold',actions=[])
    return result

def completed(text,result):
    if not isinstance(result,dict):return result
    if result.get('state')=='done' and not CLOSED.search(text) and EXCLUDED.search(text):
        return dict(result,state='none',actions=[])
    return result

# Prioritize current instructions over explicitly old material
HISTORY=re.compile(r'前(?:の|回|便|述の旧)|以前|過去|前日|先日|先(?:の|ほどの)(?:指示|連絡|依頼)|古い|従来|当初|変更前|改定前|差し替え前|旧(?:版|指示|依頼|文面|メール)|廃止済|無効')
CURRENT=re.compile(r'今回|現在の|今の|最新|新たな|新しい|今日の|本日の|新(?:指示|依頼)|変更後|更新後|改定後|今から|これから|訂正|その代わり|代わりに|正しくは|今度の')
RETAIN=re.compile(r'いずれも有効|両方とも有効|そのまま有効|引き続き有効|変更なし|そのまま継続')

def current_action(text,result):
    if not isinstance(result,dict) or result.get('state') not in ('action','conditional'):return result
    text=norm(text); requests=clauses(text)
    if len(requests)!=2 or RETAIN.search(text):return result
    a,b=requests
    if a[0]==b[0]:return result
    first=text[:a[4]]
    between=text[a[4]:b[4]]
    old=HISTORY.search(between)
    new=CURRENT.search(between)
    if new and (HISTORY.search(first) or (old and old.start()<new.start())):
        return dict(result,actions=[b[0]])
    if old and CURRENT.search(first) and (not new or new.start()<old.start()):
        return dict(result,actions=[a[0]])
    return result

# Apply an assignment to this recipient, independent of people on copy
YOU=r'(?:あなた|貴方|貴殿|受信者(?:ご?本人)?|宛先のご?本人|受取人)'
ASSIGNED=re.compile(YOU+r'(?:が|は)[^。\n]{0,10}(?:担当|責任者|対象)[でとな]|(?:担当|責任者|対象)[^。\n]{0,5}(?:は|が|=|：)'+YOU+r'|'+YOU+r'(?:の方)?(?:だけ|のみ)?(?:に|へ)(?:だけ|のみ)?(?:は|、)?(?:お願い|依頼|ご?対応|ご?担当)|受信者ご?本人(?:に|へ|が|は|様)')
COPY=re.compile(r'別の方|他の(?:方|受信者|人)|同報|[Cc][Cc]|残りの(?:方|人)|その他の|それ以外|ほかの(?:方|人)|他の宛先')
NEGATED=re.compile(r'ではありま(?:せん|すが)|ではなく|ではない|対象外|でない|の代わり|(?:あなた|受信者)[^。\n]{0,14}(?:不要|免除|参考まで)')

def assigned(text,result):
    if not isinstance(result,dict) or result.get('state') not in ('none','done','conditional'):return result
    requests=clauses(text)
    if len(requests)!=1 or not ASSIGNED.search(text):return result
    code,clause,tail,start,end=requests[0]
    if CLOSED.search(text) or BAN.search(text) or NEGATED.search(text):return result
    # A restriction to this addressee does not require checking external eligibility.
    scope=re.sub(YOU+r'(?:に|へ)?(?:限り|だけ|のみ)','',text)
    if conditional_evidence(scope):return result
    if not COPY.search(text) and result['state']!='conditional':return result
    if re.search(r'不要|免除|古い|旧版|引用|取りやめ',tail):return result
    return dict(result,state='action',actions=[code])

# Check a preceding addressee sentence if the subject is omitted

def subject_continuity(text,result):
    if not isinstance(result,dict) or result.get('state') not in ('action','conditional'):return result
    text=norm(text)
    requests=clauses(text)
    if len(requests)!=2:return result
    # A potential revision in the recipient's material is not a revision of the instructions.
    instruction_context=re.sub(r'訂正(?=(?:が|のある|の必要|箇所|事項|点|を要す))','変更点',text)
    if OTHER_CONTEXT.search(instruction_context):return result
    roles=[]
    for code,clause,tail,start,end in requests:
        restricted=conditional_evidence(clause)
        global_target=bool(ALL.search(clause))
        if not restricted and not global_target and start:
            lead=re.split(r'[。！？!?\n]',text[:start].rstrip('。！？!?\n '))[-1]
            if not conditional_evidence(lead) and not clauses(lead):
                global_target=bool(ALL.search(lead))
        if restricted==global_target:return result
        roles.append((code,global_target))
    if sum(mandatory for code,mandatory in roles)!=1:return result
    return dict(result,state='action',actions=[code for code,mandatory in roles if mandatory])

# Protect emails with explicit personal ownership and contact labels
ADDRESS=re.compile(r'[^@\s]+@[^@\s]+')
PRIVATE_OWNER=re.compile(r'本人|個人|私用|私的|自宅|当人|非公開|プライベート|個別|名簿')
CONTACT_FIELD=re.compile(r'メール|アドレス|連絡先|e-?mail|メアド',re.I)
SHARED_FIELD=re.compile(r'共(?:用|通|有)|代表|合同|一般|総合|(?<!非)公開|事務局|事務室|案内窓口|組織|チーム|団体|メーリングリスト')

def protect_contact(mail,result):
    if not isinstance(result,dict) or not isinstance(result.get('private'),list):return result
    masks=set(result['private'])
    for key,label in fields(mail['parts']).items():
        context,_,value=label.partition('【')
        context=norm(context)
        if not ADDRESS.fullmatch(norm(value.rstrip('】'))):continue
        if PRIVATE_OWNER.search(context) and CONTACT_FIELD.search(context) and not SHARED_FIELD.search(context):
            masks.add(key)
    return dict(result,private=sorted(masks))

def predict(client, chunk):
    """Run exactly two independent, serial model requests on a four-message batch."""
    masks = classify_masks(client, chunk)
    tasks = clean_tasks(client, chunk)
    output = {}
    for key, mail in chunk.items():
        text = body(mail)
        privacy = ensure_ids(mail, masks.get(key, {}))
        todo = require_condition(text, overt(text, tasks[key]))
        record = {**privacy, **todo}
        for refine in (trim_extras, audience, conflict, completed, current_action, assigned, subject_continuity):
            record = refine(text, record)
        output[key] = protect_contact(mail, record)
    return output
