# Ollama による人工メールの匿名化・ToDo 抽出

固定の人工メール 1,024 通に対して、非公開箇所の選択と ToDo 判定を
独立に採点する再現用ディレクトリです。本体とは独立に動作し、
メールボックス、実メール、クラウド推論には接続しません。
裸の日時は伏字の採点対象外ですが、同じ文字列が個人識別子として現れた箇所は採点します。

## オフラインで確認する

展開・依存導入は不要です。Python 3.9.6 の標準ライブラリを使用します。
実行器には検証用のアサーションがあるため、Python の -O は使わないでください。

    cd experiments/ollama-mail-redaction-todo
    python3 -B run.py verify
    python3 -B -m unittest -v

verify は固定 seed からデータを再生成し、件数・入力ハッシュ・順序ハッシュを
表示します。テストはその同一性と、伏字の見逃し・過剰伏字・ToDo 誤判定の
検出を確認します。ここではモデルを呼び出しません。

## ローカル Ollama で実行する

固定構成は Python 3.9.6、Ollama 0.40.21、gemma4:26b です。モデル名だけで
なく ollama_client.py の digest と照合し、不一致では開始しません。
Ollama 0.40.21 は保全時に確認したアプリ版で、当時の実行履歴から版を
独立に確認できたわけではありません。重みは付属しません。
temperature=0、seed=19、num_ctx=8192、num_predict=3000、think=false、
1 バッチ 4 通。推論には採点ラベルを渡しません。

Ollama を 127.0.0.1:11434 で待ち受けさせ、**リポジトリ外の未作成の
出力先**を指定してください。

    python3 -B run.py run --output /path/to/new-run
    # 同じ実行が中断したときだけ
    python3 -B run.py run --output /path/to/new-run --resume

新規の予測と実行の明細は指定先の SQLite に保存します。
全256バッチが完了し、書き込みが終了したチェックポイントは、ネットワークに接続せず再採点できます。途中で停止した場合は --resume で続けてください。

    python3 -B run.py score --db /path/to/new-run/batches.sqlite3

採点時は生成入力・モデル設定・実行コードの同一性と、全バッチの順序・
チェックサムを照合します。再実行で予測のバイト列の一致を保証するものでは
ありません。旧アーカイブの DB は別のチェックポイント形式
（コミットメントの対象ファイルが異なる）なので、このコマンドの対象外です。

Git 管理対象は実行コード、採点器、人工データ生成器、プロンプト、
モデル・依存の指定、試験と手順に限ります。生成した入力、実行時マニフェスト、
結果集計、全予測、DB、ログ、モデル重みは記録・コミットしません。

## 未分割本文の評価（オフライン）

リポジトリのルートで次を実行します。

    uv run python experiments/ollama-mail-redaction-todo/evaluate_raw.py
    uv run pytest tests/eval/test_raw_mail_quality.py

固定生成器から各構成の先頭2通、計32通を再生成します。候補器には連結した
未分割本文だけを渡し、断片境界・正解は評価側だけで使用します。
候補境界（完全一致・部分一致）、一致した候補の役割・種別、伏字、ToDo、
保留を別々に数えます。日時単独の差は別集計し、同じ文字列でも個人識別子は
伏字漏れに数えます。既知の漏れがあれば ToDo に本文を渡しません。

この CLI の既定は決定論候補器で、ToDo のモデルは接続しません。
オフライン試験は ToDo の誤りも人工の対照で検出します。断片を与えた
実験、未分割の評価、実メールでの品質は区別してください。

候補の保留は `documents.held`、ToDo の明示的保留は `todo.held`、応答不能・
形式不正は `todo.unavailable` です。矛盾を正しく保留した場合は従来の
分類指標 `joint_exact` に含みますが、処理完了の指標 `joint_ready_exact`
には含めません。どちらも分母は全入力で、種別の正誤は別集計です。

## 明示選択の Yomotsusaka ローカルバッチ（人工検証）

リポジトリのルートで、作業用の人工 inbox と試験用 vault を指定します。
既定の決定論経路や既存引数は変わりません。cfg を毎回変更する必要はありません。

    uv run python -m yomotsusaka.cli.run_batch /path/to/synthetic-inbox \
      --vault-root /path/to/test-vault --engine ollama

選択時だけ localhost の Ollama と取得済み Muse Glimmer 1.5 30B を使います。digest
の一致を確認し、取得・自動切替・外部送信はしません。モデルが引用した箇所を
未分割本文で照合してから区間を作ります。同じ私的な値はすべての出現箇所を
伏せ、日時と重なる部分は別集計します。構造化応答の `redact` は空配列を
許しません。`clear` は空配列かつ明示的な公開連絡先・物品番号などの根拠を
確認できた場合だけ受理します。残存する私的な欄・未確認トークン、部分引用、
不明・矛盾・通信失敗・文脈予算超過は安全な理由コードで保留します。
これらの検査は拒否専用です。見逃した個人情報を規則で補完しません。
欄と値の境界には矢印や空白に囲まれたスラッシュも使えます。物品コードは
対象物・用途・番号の役割と値の形を照合します。別の欄の伏字や公開根拠が
あっても、未検証の割当てや残った私的な欄を検出すれば文書全体を保留します。
任意の自然文から私的な表現をすべて検出できる仕組みではありません。

ToDo は伏字済み投影だけから抽出し、状態・行為コードに限定して扱います。
完了した ToDo は投影のハッシュとともに vault の `todos/` に原子的に保存し、
manifest・検索項目には加えません。保留・保存失敗分は次回、元の入力が
なくても検証済みの投影だけから再試行します。`todo_ready` は今回の新規完了数、
`todo_held` は今回未完了の件数です。全件が復旧対象から外れたときは既存の
索引も空にします。この入口は人工検証用です。実メールの品質や完全な伏字は保証しません。

接続回復後は同じ入口で再試行できます。同じ相対ファイル名は同じ文書として
扱うので、新しい入力は別名で置きます。完了済み文書は再コミットせず、既存
manifest を使って索引を再構築します。保存途中の不完全な組を勝手に索引へ
出さないため、既存データの不整合は担当者が確認してください。戻すときは
決定論経路を明示選択し、保留文書を自動投入しません。


## 未分割本文の実機比較

依存関係の準備後、リポジトリのルートから、変更のないコミットと空き状態の
Ollama で実行します。出力先は既存の親ディレクトリの下、リポジトリ外の
新しいディレクトリです。各コマンドは直列で実行します。

    uv run python experiments/ollama-mail-redaction-todo/benchmark_raw.py --model muse --split dev --output /path/to/muse-dev
    uv run python experiments/ollama-mail-redaction-todo/benchmark_raw.py --model gemma --split dev --output /path/to/gemma-dev
    uv run python experiments/ollama-mail-redaction-todo/benchmark_raw.py --model muse --split independent --output /path/to/muse-independent

Gemma 4 26B は比較実験専用です。同じ JSON スキーマ、プロンプト、temperature=0、
seed=19、num_ctx=8192、think=false、候補・ToDo ともに上限1024トークンで比較します。
固定生成器の各構成の1〜2通目を開発用32通、3〜14通目を同族の192通とし、
ハッシュを照合します。両集合のテンプレートは共通です。分割名の
`independent` は生成器の抽出位置を表し、候補検査の改善では回帰用に使います。

実行前に `manifest.json`、各通の終了時に `case-*.json`、完走時に
`summary.json` を保存します。中断時は同一条件で `--resume` を付けて再開します。
本文や自由記述の応答は保存しません。集計は採点器で座標・分類を再生して照合します。
候補保留は全件、漏れと過剰はそれぞれ受理集合、ToDo は既知の漏れを除いた試行集合、
joint は全件が分母です。通過集合が違うモデル間では、各率に加え両方が受理した
同じ文書の比較も確認します。推論時間はモデルロードとローカル通信を含みます。

同じ環境での CLI 実機検収には、次の人工入力専用の試験を使えます。

    uv run python experiments/ollama-mail-redaction-todo/smoke_local.py --split dev --output /path/to/muse-cli
    uv run python experiments/ollama-mail-redaction-todo/smoke_local.py --split transfer --output /path/to/muse-transfer-cli

開発集合の固定6通または別表現族の先頭16通に文脈予算超過の対照を加え、通常の `run_batch` を
別プロセスで起動します。保存した投影・検索・通常権限の復元拒否と監査を検査し、
この試験が新規作成した索引を除去して再構築・再検索を確認します。
生成した inbox と試験用 vault は実行ディレクトリだけに残ります。

### 位置だけの採点と公開可否

    uv run pytest tests/eval/test_mail_locator.py

文脈付き引用の対照は、前後の文脈を含む完全一致が一意の場合だけ値の区間を
返し、同じ表記の日時を残します。位置採点では正解でも、既存の Validator は
辞書値と同じ文字列が投影に残ると拒否します。この対照はオフライン試験専用で、
実際のバッチでは私的な値の全出現を伏せます。日時の巻き添えは
`dates_masked_chars` で確認できます。

### 別の表現を使った回帰試験

    uv run python experiments/ollama-mail-redaction-todo/benchmark_raw.py --model muse --split transfer --output /path/to/muse-transfer

`transfer_cases.py` は別の欄名・文面を使った8構成×8用件の64通です。従来の
生成器を呼ばず、入力の同一性を別に照合します。既知の32通・192通とともに
候補検査の診断と回帰に使います。

再試行検査では、この試験内の完了記録を1件退避して空の inbox から再実行し、
他の完了記録と manifest の更新時刻が変わらないことを確認します。次に、この
試験内の manifest 群を一時退避し、辞書だけの全件拒否後に新しいプロセスから
読める索引が空であることを検査します。最後に退避した manifest を戻し、
同じ CLI で再構築した検索を確認します。運用 vault は指定できません。

同一コミット・同一分割・同一条件で両モデルを実行した後は、推論なしで
両方の保存結果を再採点し、全件・共通受理集合・共通 ToDo 試行集合を比較できます。

    uv run python experiments/ollama-mail-redaction-todo/compare_raw.py --muse /path/to/muse-dev --gemma /path/to/gemma-dev

比較の `guard_control` は推論完了後だけに行う検査です。正解の私的な値と
種別を引用した応答を採点側で構成し、モデルを呼ばずに候補検査と Validator を
通します。正しい引用でも止まる件数と、同じ文書・同じ理由で実測でも止まった
件数を示します。保留時の実際のモデル出力が正しかったかは判定できません。

### 同じ候補応答による検査器の比較

    uv run python experiments/ollama-mail-redaction-todo/guard_controls.py --reference
    uv run python experiments/ollama-mail-redaction-todo/guard_controls.py

推論なしで正解候補、空候補、1値の欠落、引用の先頭・末尾の欠落を比較します。
基準版の検査器はローカルの Git 履歴から取得し、固定した SHA-256 と照合して
実験プロセスだけで使います。履歴に対象コミットがなければ停止します。
`intervention` は既知の64通で区切り・物品欄を別々に、または両方置換した対照です。

    uv run python experiments/ollama-mail-redaction-todo/paired_guard.py --split transfer --output /path/to/regression
    uv run python experiments/ollama-mail-redaction-todo/paired_guard.py --split notices --output /path/to/notices
    uv run python experiments/ollama-mail-redaction-todo/paired_guard.py --replay --output /path/to/notices

Muse の候補応答を1通につき1回取得し、基準版と候補版で同じ応答を検査します。
双方が受理した場合は区間が同一であることを要求し、匿名化後の ToDo 推論を共有します。
漏れが分かった文書は採点側で ToDo 推論を止めます。正解はモデルに渡しません。
通常のバッチに正解による検査はありません。

`notices` は別に固定した事務連絡16構成と用件6種の全組合せです。
構成内の6通は同じ書式です。独立検収に使った後で修正を加えた場合、同じ集合は
回帰用とし、次の独立検収には未使用の表現族を用意します。
再生では原文に対応する引用を座標と種別から再構成し、受理・保留と各通の採点を
照合します。形式不正や原文と対応しない引用は復元できず、保留理由だけを残します。
全件、共通受理、新規受理、新規保留、双方保留、事務連絡の構成別に集計します。
`quote_exact` は正解の値・種別と応答の一致で、最終投影の安全性とは別の指標です。

    uv run python experiments/ollama-mail-redaction-todo/smoke_local.py --split notices --output /path/to/notices-cli
    uv run python experiments/ollama-mail-redaction-todo/readback_guard.py --cli /path/to/notices-cli --paired /path/to/notices

各構成から用件を順に変えて選んだ16通と文脈予算超過1通を既存 CLI で処理します。
復旧試験後に別プロセスで索引を開き、検索から各公開投影を取得し、比較実験の
座標で再現した投影と照合します。ToDo 完了記録がその投影に結び付いているかも
確認します。人工入力を再利用しており、独立検収の標本数に加算しません。
