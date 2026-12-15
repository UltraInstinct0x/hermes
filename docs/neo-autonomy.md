# Hermes Neo v5.3 · Bot işi nasıl ilerletir?

**Goku için uygulama planı.** v5.2'nin üstüne Fable'ın kart incelemesini ve Board kurulumunda ortaya çıkan uygulama kurallarını ekler (§5, §6). Neo Board'undaki kartlar bu belgeye bağlıdır. Bir kartın gövdesiyle bu belge çelişirse kart gövdesi geçerlidir; fark bu belgeye geri yazılır.

**Öneri:** Kalıcı işi Kanban'a yaz. Gerekiyorsa kartı Goal loop ile çalıştır. Dispatcher hazır işi alır. Cron duran işi sınıflandırır. Ayrı izleyici gateway'i denetler. Bot çözümü sınar ve skill'e yazar. Goku yalnız gerçek karar gerektiğinde devreye girer.

## 1 · Terimler ve sürüm farkları

- **Goal:** Kabul koşulu olan sonuç. Kalıcı işte Board'un üst kartı.
- **Todo:** Yürütülebilir adım. Kalıcı işte Board kartı; kısa işte session listesi.
- **Subgoal:** Ara sonuç. Kalıcı işte kendi Todo'larını bekleyen kart.
- **Recovery:** Duran bir iş için ayrı, sınırlı worker çalışması.
- **Karar:** İşin ilerlemesi için Goku'nun sağlaması gereken girdi, kapsam veya izin.
- **Projection:** Ana kayıttan üretilen görünüm. Plan, Vault ve Neo bu görünümü okur.
- **Uygulama kartı / kabul kartı:** Her PR iki karttır. Uygulama kartı kodu yazar ve review'a devreder. Kabul kartı merge ve deploy'dan sonra Box'ta kanıt toplar (§6).

| v5.1 | v5.2 |
| --- | --- |
| Üç tur; bütçe Recovery kartında | Altı tur; üç deneme asıl kart ve hata sınıfında |
| Tipsiz bloklar seçilir; tipli kayıt bekler | Recovery ayrı rotada; cron tipli terminal kayıtları da tüketir |
| Sonuç, block nedeninden çıkarılır | Yapılandırılmış kanıt; metin yalnız testli yedek |
| Dış izleme PR 2'de | Box dışında izleme ve upstream sözleşme testi PR 1'de |
| Vault, hafıza PR'ını bekler | Vault yalnız PR 2 Box kabulünü bekler |

| v5.2 | v5.3 |
| --- | --- |
| Her PR tek kart | Her PR bir uygulama ve bir kabul kartı; uygulama review'da biter, Goku'nun onayı merge'dür |
| PR 2 tek parça | PR 2a (karta yükseltme, goal_mode, kilitli create) ve PR 2b (sınıflandırma, Recovery, bütçe); 2b, 2a'nın duruş tablosuyla boyutlanır |
| `gave_up` hata sınıflarından biri | `gave_up` tetikleyicidir; sınıf son run sonucu + `exit_kind` |
| Toplam deneme tavanı sayısız | Kart ve dönem başına toplam tavan N (öneri 6, karar Goku'nun) |
| Triage filtresi harness'te | `auto_decompose` core'da çalışır; pilot Board'da kapalı, parçalamayı harness seçerek çağırır |
| PR 4, PR 3'ü bekler | PR 4, PR 2b kabulünü bekler; Goal ayrıca PR 3 kabulünü bekler |
| Vault yazımı "eski revision reddedilir" | Vault API'de compare-and-swap yok: yazmadan hemen önce hash, işaretle sınırlı bölüm, kalan yarış penceresi belgelenir |
| Haftalık rapor senaryosu kabulde yok | PR 3 kabulünde uçtan uca tekrar |
| Board kurulumu tanımsız | §6: alanlar açılışta sabit, `review_dispatch` kapalı, zorunlu CI, atama = başlatma, model sabitleme |

**Okuma anahtarı:** `B` = [Agent, eb729a56998](https://github.com/NousResearch/hermes-agent/tree/eb729a56998). `N` = [Neo, 74ef72bee8ec](https://github.com/UltraInstinct0x/hermes/tree/74ef72bee8ec23d3bb24dfb0b2eb95a243907a6f). **Kod** sabit revizyonu, **Box** iletilen canlı kontrolü, **Öneri** yeni davranışı gösterir.

## 2 · Box'ın hazır parçaları

**1. Ralph loop — kodda var, Box'ta etkin.** `/goal` session'a aittir. Yardımcı judge her turdan sonra `done`, `blocked`, `continue` veya `wait` döndürür. Devam metni user-role girdisi olur; system prompt yeniden kurulmaz. Gateway yerel chat için authority kullanır; diğer yollarda adapter FIFO'ya ekler. `BLOCKED` imkânsızlık, kapsam veya eksik insan girdisi için Goal'ı duraklatır. Mevcut akış durum bildirimi verir; kendiliğinden Needs You kartı açmaz. `gave_up` ise Kanban run sonucudur. Box: `goals.max_turns: 20`; `auxiliary.goal_judge`: `openai-codex/gpt-5.6-luna`.

**Kaynak:** `B:hermes_cli/goals.py:1–6,133–142,916,1659–1667,1695–1698`; `B:gateway/run_goals.py:346–403`, `_post_turn_goal_continuation`.

**2. Kanban — kodda var, dispatcher Box'ta etkin.** `claim_task` tek yazma işlemiyle `ready → running` geçişi yapar. Eşzamanlı ikinci claim kaybeder. `_default_spawn` atanmış profile ve workspace'e bağlı ayrı OS süreci başlatır. Dispatcher yalnız atanmış kartları (`assignee IS NOT NULL`) çalıştırır. Triage decomposer, profil açıklamalarından iş grafiği önerir. Dispatcher bunu `auto_decompose` açıkken çağırabilir. `orchestrator_profile`, parçalama sonrası üst kart sahibini seçer; decomposer'a o profilin skill veya prompt'unu yüklemez. Üst kart uygun olduğunda kendi worker'ı ile sonuçları değerlendirir. Ayrı, devamlı çalışan orkestratör skill'i bu ayarın parçası değildir.

**Box:** `dispatch_in_gateway: true`, aralık 60 sn, `failure_limit: 2`, `auto_decompose: false`, `review_dispatch: false` (2026-12-15'ten beri). `auxiliary.profile_describer` ayarlı. `orchestrator_profile` ve `default_assignee` boş. Gerçek auto-decompose turu ve fiilî atamalar gözlenmedi.

**Kaynak:** `B:hermes_cli/kanban_db.py:2130–2162`, `claim_task`; `B:hermes_cli/kanban_db_dispatch.py:1625,1652–1658,1883–1956,2190,2515–2648`, `_dispatch_lane_task`, `_default_spawn`, `review_dispatch_enabled`; `B:gateway/kanban_watchers_dispatcher.py:346–382`, `auto_decompose_tick`; `B:hermes_cli/kanban_decompose.py:129–219,274–290,303+`; `B:hermes_cli/kanban_db_graph.py:90–116,154–165`, `decompose_triage_task`; `B:website/docs/user-guide/features/kanban.md:804–843`.

**3. Uyanma — canlı rapor ile kaynak arasında fark var.** Box kontrolü, session heartbeat bulmadı; cron ticker canlılık damgasını gördü. Sabit upstream kaynakta ise `HeartbeatManager` ve gateway idle re-entry yolu var. Yeni komut olarak `/heartbeat` emekli; belgede karşılığı `/loop … --later --forever`. Eski kayıtlar çalışabilir. Canlı Box'ta Neo'dan kullanılabilirliği doğrulanmadı. **Plan, session heartbeat'e dayanmaz.** Board denetimini session dışındaki native cron tetikler.

**Kaynak:** `B:hermes_cli/cron.py:74–94,468–497`; `B:hermes_cli/heartbeat.py:156,224+`, `HeartbeatManager.due_prompt`; `B:gateway/run_goals.py:145–211`, `_heartbeat_poll_watch`; `B:website/docs/user-guide/features/loops.md:114–133`; `B:tools/cronjob_tools.py:1085+,1303+`, `cronjob_manage`.

**4. Agent skill'i ve Curator — kodda var, Box'ta etkin.** `skill_manage` bir skill oluşturur veya günceller. Curator bakım için aday seçer; gateway 60 saniyede bir uygunluğunu yoklar. Bu, her dakika model çalıştırdığı anlamına gelmez. Box'ta `guard_agent_created: false`, `creation_nudge_interval: 15`, `auxiliary.curator` ve `curator` etkin. Background yazma yolu ayrı koruma kullanır. Curator, bir skill'e ek yetki vermez.

**Kaynak:** `B:tools/skill_manager_tool.py:45–57,471+,791+`; `B:agent/curator.py:932+,1206+`, `run_curator_review`, `maybe_run_curator`; `B:gateway/run.py:4088–4091,4259`.

### Fable'ın kod incelemesi: doğrulama özeti

- **Doğrulandı — kart Goal loop çalıştırır.** `tasks.goal_mode` ve `goal_max_turns` şemada var. Dispatcher bu ayarları geçirir. Gateway worker ilk turu sayar. Judge `BLOCKED` sonucunu `block_fn` ile karta yazar. Callback, `expected_run_id` ile çağırır ve `kind` vermez. Kartın insan girdisi beklediği sonucu buradan çıkmaz.
- **Kaynak:** `B:hermes_cli/kanban_db.py:853–858,3159–3170`; `B:hermes_cli/kanban_db_dispatch.py:2602–2605`; `B:gateway/session_kanban.py:281–293,411–451`; `B:hermes_cli/goals.py:1761–1868`, `run_kanban_goal_loop`.
- **Doğrulandı, bir ayrıntıyla — dört block türü.** `dependency`, `needs_input`, `capability`, `transient`. `gave_up` kartı `blocked` yapar; SQL, `block_kind` atamaz. Yeni kartta NULL kalır. Önceki tür kaldıysa NULL garantisi yoktur. `block_task(kind=…)` yalnız tipi ve canlı run'ı olmayan blocked kartı koşullu UPDATE ile sınıflandırır. `unblock_task` da koşulludur; kart yeniden blocked olmadıysa ikinci çağrı `False` döner.
- **Kaynak:** `B:hermes_cli/kanban_db.py:112,3084–3131,3516–3557`; `B:hermes_cli/kanban_db_dispatch.py:1341–1460`, `_record_task_failure`.
- **Doğrulandı — yarış ve triage.** `create_task` anahtarı yazma transaction'ından önce kontrol eder. Eşzamanlı create iki satır ekleyebilir. `_route_block` aynı tür ikinci blokta `block_loop_detected` yazar ve kartı triage'a taşır. `list_triage_ids` tür/olay filtresi vermez; native auto-decompose bu kartı da aday alabilir.
- **Kaynak:** `B:hermes_cli/kanban_db.py:116,1184–1210,3174–3200`; `B:hermes_cli/kanban_decompose.py:339–343`; `B:gateway/kanban_watchers_dispatcher.py:346–382`.
- **Doğrulandı — notifier, skill ve veto.** `kanban_notify_subs` cursor ile aboneye olay taşır. `blocked`, `gave_up`, `crashed` dahildir. Bu mesaj tek başına Neo Kararı değildir. `tasks.skills`, worker ilk prompt'una yüklenir. `pre_tool_call` veto sonucu handler'dan önce döner.
- **Kaynak:** `B:hermes_cli/kanban_db_notify.py:350–405`; `B:gateway/kanban_watchers_notifier.py:47,333–337,768+`; `B:gateway/session_kanban.py:44–55,411–417`; `B:tools/calls.py:234–254,449–452`.

### v5.1 incelemesi · Beş bulgunun durumu

1. **Doğrulandı: zincir yolu.** Goal loop bütçe sonunda `block_fn` çağırır; worker `kind` vermez. Park edilen kartın run'ı kapanır. Tipsiz Recovery, v5.1 seçim koşuluna uyar. Bu, tasarım açığıdır; Box'ta zincir gözlenmedi. `B:hermes_cli/goals.py:1857–1865`; `B:gateway/session_kanban.py:440–442`; `B:hermes_cli/kanban_db.py:3159–3170,1816–1846`.
2. **Doğrulandı: olay bütçesi yenilenebilir.** `unblock_task` önceki türü saklar. `_route_block` tür farklıysa sayacı 1 yapar; tipsiz judge ile tipli cron arasında böyle olur. Yerinde sınıflandırma da 1 yazar. Limit 2 bu örüntüyü kesmez. `B:hermes_cli/kanban_db.py:3117–3131,3191–3200,3537–3546`.
3. **Doğrulandı: tur ≠ deneme.** İlk probe bir tur tüketir. Üç turda, tur başına bir deneme ile en çok iki deneme kalır. Judge `done` derse kapanış turu isteyebilir; son turdaysa bütçe engeli önce gelir. `B:hermes_cli/goals.py:1800–1802,1843–1865`.
4. **Doğrulandı: yapılandırılmış sonuç kaybolur.** Ulaşılamaz hedef, kapanmayan worker ve tur sınırı aynı tipsiz block callback'ini kullanır. Son iki durum aynı `outcome=blocked_budget` değerini taşır. `outcome` ile `reason` birlikte okunmalı. Gateway çağıranı dönen sözlüğü saklamaz. `B:hermes_cli/goals.py:1787–1794,1835–1865`; `B:gateway/session_kanban.py:440–451`.
5. **Doğrulandı: eski tür kalabilir.** `_record_task_failure` kartı bloklar ve `gave_up` ekler; türü değiştirmez. v5.1'deki ayrı kayıt için tüketici tanımı yoktu. Native `TERMINAL_KINDS`, `gave_up` dâhil olayları cursor ile okur; bu kendi başına karar rotası değildir. `B:hermes_cli/kanban_db_dispatch.py:1423–1460`; `B:gateway/kanban_watchers_notifier.py:47–55,333–336`.

## 3 · Tek iş kaydı ve doğrudan yönlendirme

**Kanban kart ağacı.** Alt kartlar bağımsız yürür. Üst kart, gerekli sonuçları aldıktan sonra kabul kontrolünü yapar.

**Öneri:** Bot Chat veya normal chat, mevcut Board ve kart kimliğini kullanır. Yetkili profil başka session'dan aynı kartı günceller. Başlık yerine kimlikle bağlan. Üst kartta kabul koşulu; alt kartta sahibi, kapsamı ve kanıtı olsun. Kanban event ve run'ları tek kalıcı kayıt olsun. Vault/spec aynı ID'leri ve durumu yansıtacak. İnsan notları kendi yerinde kalır.

**Yapı:** Goal, Subgoal kartlarını bekler. Subgoal, kendi Todo'larını bekler. Bu kenarlar gerçek önkoşullardır. Bağımsız kardeşleri gruplamak için birbirine bağlama. Kimlik `tasks.id` ve Board kapsamıdır. `session_id` yalnız kökene işaret eder; arama anahtarı değildir. Kalıcı Goal gerekirse `goal_mode` taşır. Session Todo ikinci kalıcı kayıt olmaz. Judge, worker cevabını kart başlığı ve gövdesiyle karşılaştırır: karta yükseltilen her işin gövdesi kabul koşulunu yazar.

**Kilitli create (v5.3, PR 2a):** Native `idempotency_key` yazma transaction'ının dışında kontrol edilir; eşzamanlı iki create iki satır ekleyebilir. Sohbetten kart açan ilk PR 2a olduğu için Board başına tek harness kilidi 2a'ya aittir: kilit altında işlem anahtarıyla (arşivdekiler dahil) ara, yoksa oluştur.

### Çalışma yönlendirme matrisi

| İş koşulu | Bot'un seçimi |
| --- | --- |
| Bir konuşma; tek geri alınabilir adım | Aynı turda yap. |
| Aynı session; çok adım veya kabul koşulu | `todo_list` ile adımları izle. Gerekirse `/goal` ve metin Subgoal ile turu sürdür. |
| Kısa, ayrılabilir paralel inceleme; parent sonucu alır | `delegate_task` child'ı çalıştırır. Parent kanıtı toplar. Pilot: depth 1, en çok iki eşzamanlı child. |
| Session kapanınca kalmalı, ayrı workspace gerekli veya başka profil yürütecek | Kanban kartı aç. Dispatcher worker'a verir. Birden çok tur gerekiyorsa `goal_mode` kullan. |
| Takvim işi başlatıyor veya Board önceki çalışmadan kaldı | Native cron bir occurrence ve gerektiğinde denetim turu başlatır. |
| İnsan girdisi işin bir kısmını durdurdu | Kısa seçim için `clarify`; kalıcı Karar için Board. Bağımsız işleri sürdür. |

Kuralları sırayla uygula: önce yetki ve kalıcılık, sonra izolasyon ve paralellik, sonra sunum. Skill yolu önerir. Handler yetkiyi, kart kimliğini ve işlem anahtarını doğrular. Decomposer'ın profil önerisini kapsamla sınırla. Native claim, çalıştırma hakkını verir. Cron veya reconnect aynı işi ayrıca child olarak başlatmaz.

**Kaynak:** `B:tools/todo_tool.py:29–64,344+`; `B:hermes_cli/goals.py:1327+`; `B:agent/subagents/config.py:81–113,168–178`; `B:agent/subagents/spawn.py:647–652`; `B:hermes_cli/kanban_db.py:1116–1145`.

### Bot ne zaman tekrar işe girer?

**Uyanma.** Dispatcher hazır işi her zamanki gibi alır. Cron eksik kalan işi inceler. Ayrı bir dispatcher kurulmaz.

1. Native dispatcher hazır kartları işler. Üst kart worker'ı çıkan sonuçları kabul koşuluyla karşılaştırır.
2. Cron `status='blocked' AND block_kind IS NULL AND current_run_id IS NULL` koşulunu kullanır. Recovery işaretli kartları hariç tutar. İşaret: create çağrısının kendisinde `created_by="recovery-supervisor"` ve `creator_task_id=<asıl kart>`; böylece işaret ve bağlantı ilk claim'den önce vardır. `ready` ve `running` kartlara dokunma.
3. Normal tipsiz kartı `block_task(kind=…)` ile sınıflandır. İlk Recovery'yi yalnız `True` dönen süreç oluşturur. Olay ID'si create ve replay kimliğidir, bütçe kimliği değildir.
4. Recovery kartında `goal_mode: true`, `goal_max_turns: 6` kullan. Bir probe, üç deneme, bir kapanış ve bir yedek tur. Handler tur başına en çok bir deneme ayırır ve denemeyi eylemden önce defterde rezerve eder. Test geçtiğinde worker `kanban_complete` çağırır; judge `done` bunun yerine geçmez. Başarı kanıtı varsa aynı engel hâlâ güncelse asıl kartı yalnız bir kez aç. Başarısız, sınırı dolmuş, doğrulanmamış veya arşivlenmiş Recovery başarı değildir: doğrudan asıl kartta tek `needs_input` Karar'a gider; Recovery başlatmaz.
5. Doğrulanmış ve tekrar kullanılan çözümü `skill_manage` ile oluşturur veya günceller. Hata belirtisini, önkoşulu, testi ve geri alma adımını yazar. Temiz bir worker'da tekrar dener. Curator bakımını yapar. Sonraki olayda uygun skill varsa önce onu kullanır.

**Recovery defteri (v5.3):** Tek, harness'e ait kayıt; anahtar Board + `tasks.id`. Deneme bütçesini, cursor'ları ve kodlu kanıtı tutar. Kartın durumunu asla yazmaz. Defter ile Board çelişirse Board kazanır; defter `task_events`'ten uzlaştırılır.

**Yarış ve çökme:** İki supervisor aynı karta girsin: bir `True`, bir Recovery. Sınıflandırma commit'inden sonra süreç düşerse cron sınıflandırma olayını yeniden okur. Ayrı iş cursor'u oluşturma sonucundan önce ilerlemez. Board'a özel ortak kilit (PR 2a) altında olay kimliğine göre var olan Recovery'yi (arşiv dahil) oku veya oluştur. Yalnız henüz çözülmemiş, güncel sınıflandırmayı onar. Native `idempotency_key` bu kilidin yerine geçmez. Aynı kilit normal create ve onarım yoluna uygulanır.

**Kalıcı deneme bütçesi:** Anahtar `Board + asıl tasks.id + sabit hata sınıfı`; sınıf başına en çok üç deneme. Ayrıca kart ve dönem başına, tüm sınıflar toplamı için bir tavan N (öneri 6; karar Goku'nun). Handler idempotent işlem ID'siyle denemeyi atomik olarak ayırır ve fazlasını reddeder. Yeni blocked olayı, unblock, retry, yeniden başlatma veya Recovery'nin tamamlanması bütçeyi sıfırlamaz. Yalnız asıl kartın yeni `completed` olayı dönemi kapatır.

**Hata sınıfı (v5.3):** Duruştan önceki son run sonucu (`crashed`, `timed_out`, `spawn_failed`, …) ile `on_kanban_worker_exited`'dan gelen `exit_kind` birlikte. `gave_up` sınıf değil tetikleyicidir; sınıf sayılırsa her duruş tek sınıfa düşer ve bütçe ayrımı anlamsızlaşır. Bilinmeyen sınıf için Recovery yok; Karar'a aktar. Recovery yalnız PR 2a kabulündeki duruş tablosunda görülen ve Goku'nun onayladığı sınıflar için açılır.

**Duruş sınıfı:** Harness, probe, deneme ve tamamlanma kanıtını kodlu olarak kaydeder. Loop'un kesin sonucu gerekirse yapılandırılmış `outcome + reason` değerini yayımlayan destekli upstream hook kullan; sabit revizyonda bu dönüş için hook doğrulanmadı. Yerel core patch yapma. Kanıt yoksa üç bilinen `reason` öneki yalnız sürüm sözleşmesi geçince yedek olur. Eşleşme yoksa otomatik eylem seçme; kanıtla incelemeye aktar.

**İnceleme kaydının sahibi:** Aynı cron, terminal olaylarını ayrı cursor'dan tüketir. Güncel tipli `gave_up` kaydını ve sonuçsuz Recovery'yi buradan alır. Yeni çalışma başlamışsa eski olayı kapatır. Tipli kartı körlemesine değiştirmez. Asıl kart zaten Karar olarak görünüyorsa onu kullan; görünmüyorsa kilit altında tek bağlantılı `needs_input` Board sorusu aç. Bu kart iş dağıtmaz; cevap asıl engel için doğrulanır. PR 2b mevcut Board yolunu kullanır; PR 3 Neo eşlemesini sınar. Kalıcı sonuçtan önce cursor ilerlemez. Gönderim aksarsa kayıt bekler ve sorumlu profil uyarı alır.

**Triage (v5.3):** Native `auto_decompose` core'da çalışır ve plugin'den filtrelenemez. Pilot Board'da `kanban.auto_decompose=false` şarttır. Harness parçalamayı seçili triage kartlarında kendisi çağırır ve son olayı `block_loop_detected` olan kartı atlar. Dış izleme PR 1'de başlar (§5).

### Durunca sor: tek Needs You köprüsü

Kalıcı işte `goal_mode BLOCKED` ve `gave_up`, aynı kart üzerinden sınıflandırılır. Standalone `/goal` ancak kalıcı Karar gerekiyorsa ilgili karta bağlanır. **Goku'nun kararı gerekiyorsa** kartı `needs_input` tipine al. Teknik duruş Tasks/Board'da kalır. Native notifier olay sinyalini taşır. Neo kartı Board'dan okur. Mevcut Neo bazı tipsiz blokları da gösterir; PR 1 bu geçişi ölçer. PR 3 pilot olaylarını sınıflandırmadan ikinci Karar olarak göstermez.

Karar anahtarı: Board kapsamında `tasks.id + task_events.id`. Recovery sonucunu ve tipli `gave_up` olayını asıl kartın güncel engeline bağla. Aynı engeli iki kez açma. Önce doğrulanmış karar yorumunu kaydet. Sonra doğru kartı ve aktif engeli kontrol et; koşullu unblock yap. Arada çökme olursa cron aynı geçerli cevabı uzlaştırır. Eski engele veya eski generation'a ait cevap reddedilir. Kabul: `ready` landing için bir `unblocked` ve bir `claimed`. Parent hazır değilse native landing korunur.

**Kaynak:** `B:hermes_cli/kanban_db_dispatch.py:1341–1460`, `_record_task_failure`; `N:docs/neo-requests.md:64–81`, **Board questions**; `N:docs/board.md:61–63`; `N:Neo/App/NeedsYouBoardFeed.swift:126+,164+`; `N:Packages/HermesKit/Sources/HermesKit/Board/BoardRequest.swift:50+`.

### Geniş ön yetki; kısa fren listesi

**Öneri, mevcut güvenlik garantisi değil:** Projeyi oku. Yalnız kart workspace'ine yaz. Kendi kartında Kanban araçlarını kullan. Profilin doğrulanmış skill'ini yaz. Profil, kart, Board, workspace ve run bağını doğrula. Tenant ve izin kapsamını her handler'da doğrula. Vault writer ayrı dar yetki ister.

Terminal için profil bazlı `command_allowlist` girdilerini dar tut. `approvals.mode: smart` yerel güvenlik katmanı olarak kalır; tek başına proje yetkisi değildir. Cron ve worker için `approvals.cron_mode` / `unattended_mode` varsayılan `deny` kalsın. Yetkili işlemi kısıtlı tool/handler ile çalıştır. Genel auto-approve yerine hedefi ve argümanı doğrula. Yazma izni bağımlı worker'a yalnız verilen kapsam kadar geçer.

**Goku'ya önce sor:** PR merge, yeni ağ açıklığı, ücretli kaynak, kimlik bilgisi işlemi, gateway restart, veri silme, release/TestFlight, upstream PR/issue, global MCP/servis ayarı, repo ve dal kuralı ayarı, kart atama (§6). **Frenler:** Stop sonrası otomatik devam yok. Belirsiz yan etkide tekrar yok. Aynı hata için en çok üç farklı güvenli Recovery denemesi; güvenli yol erken biterse dur. Yetki ihlali ve çift dispatch için kabul sınırı sıfır. Skill bu kuralları değiştiremez.

**Kaynak:** `B:hermes_cli/config_defaults.py:1600–1645`; `B:approval/gate.py:524+,1404+,1477+`; Goku'nun kuralları: `goku-rules.md`, **Ask Goku first**, üç deneme.

## 4 · Model ve Neo sözleşmesi

**Model bağımsız erişim.** Session açılışında bir yetenek manifesti oluştur: profil ve proje, yetkili tool şemaları, skill sürümleri, plugin durumları, bağlı MCP araçları ve izinleri, mem0 yolu, Neo surface desteği. Envanterde yetkisiz bağlantıyı veya gizli değeri modele gönderme. Tool schema başlangıçta sabit kalsın. Her tur, sadece güncel kartı ve değişen koşulu kısa bağlamla verir. `SOUL.md` kimliktir. Skill prosedürdür. Runtime yetkisi bunlardan ayrı kalır.

**Denetim.** `pre_llm_call` yetkili seçenekleri verir. `pre_tool_call` kapsam dışı isteği erken keser. Handler yazmadan önce doğrular. `post_tool_call` gerçek sonucu ve kanıtı kaydeder. Tur sonu, sonuç ile kart durumunu eşler. Model metni işlem kanıtı sayılmaz. Sentetik HALO tarzı vakalarda doğru müdahaleyi, yersiz müdahaleyi, kaçan müdahaleyi ve doğru sessizliği ölç. İki sağlayıcı ve küçük modelde aynı yetkiyi doğrula.

**Önerilen geçiş eşiği:** Her modelde etiketli 100 müdahale ve 100 sessizlik vakası. Gerekli müdahalenin en az %95'i gerçekleşir. Gereksiz müdahale en çok %5. Yetki, Stop ve çift dispatch vakalarında sıfır ihlal. Ortalama, bir modelin başarısızlığını örtmez.

**Kaynak:** `B:AGENTS.md`; `B:agent/system_prompt.py:772–849`; `B:agent/turn_context.py:929+`; `B:hermes_cli/plugins.py:114–137`; `B:tools/calls.py:95–119,234–254`; `N:Tools/hermes-bot-harness/__init__.py:202–244`; `N:Tools/hermes-bot-harness/eval_wakes.py:22+`.

| Neo sohbetinde olay | Gösterim ve doğrulama |
| --- | --- |
| Adım, Goal veya run ilerler | Session Todo için `todo.updated` ve `PlanCard`. Kalıcı iş için Board kimliği ve son durum. Tamamlanma kanıta bağlı. |
| Kullanıcı kısa seçim yapar | Native `clarify` veya karşılaştırma gerektiren `choice` widget. Aynı prompt ID, generation veya imzalı widget yanıtı. |
| İzin veya uzun Karar gerekir | Native `approval.respond` kendi kartında. Kalıcı Karar Needs You'da. Push/Live Activity kaydın görünümü. |
| Ölçüm, tablo veya etkileşim gerekir | `widget` tool'unun başarılı ID, revision ve directive'ini kullan. Başarısızsa `fallback_text`. |
| Dosya, HTML veya görsel hazır | Yetkili gateway dosyası için `MEDIA:`. HTML için `::preview{file=…}`. HTML bilgi gösterir, Neo'da karar veya izin cevabı taşımaz. Harici görsel için Neo'nun yükleme kuralı geçerli. |
| Rich surface yok | Sonuç, bekleme nedeni ve güvenli bağlantı sade metinde kalır. Karar cevabı yetkili istemciden gelir. |

**Sözleşme ve test:** `N:docs/chat.md` §2; `N:docs/quick-actions.md` §1–8; `N:docs/widgets.md` §2, §13; `N:docs/neo-desktop-surface.md` §1–2, §4. Neo: `N:App/Views/Chat/TurnExtras.swift:13+`, `N:App/Views/Widgets/ReplyBody.swift`, `N:Packages/HermesKit/Sources/HermesKit/Desktop/ReplyMarkers.swift:71+`. Agent: `B:tools/clarify_tool.py:115+`, `N:Tools/hermes-app-widgets/__init__.py:178–197`, `N:Tools/hermes-app-push/core.py`. Mock'lar: `N:Tools/mock-hermes/backend.py`, `N:Tools/mock-hermes/widgets.py`, `N:Tools/mock-hermes/desktop_surface.py`. Cihazda render mock'la kanıtlanamaz; PR 3 kabul kartında ayrı sınanır.

### Mevcut Neo bağlantıları ve salt okunur görünüm

**Box'tan bildirilen sürümler; etkin yol ayrıca ölçülecek.** Aynı görevi yapan ikinci plugin kurma.

| Bileşen | Kullanım ve PR 1 kontrolü |
| --- | --- |
| `hermes-bot-harness` 0.4.0 | Mevcut hook'larda manifest ve gözlem. Eski kayıt ikinci dispatch veya eski policy üretebilir. |
| `hermes-app-widgets` 1.6.1 | Mevcut `widget` kontratı. Bir tool adı, bir handler, güncel revision. |
| `mem0-goku` | Yetkili arama ve skill'den ayrı olgu kaydı. `auto_recall=false`: her mesaja otomatik anı eklenmez, arama ve yazma sürer. |
| `hermes-app-push` 1.4.11; `hermes-bot-push` 0.2.0 | Mevcut yollarda olay, cihaz ve bildirim türünü karşılaştır. İkisi aynı olayı gönderiyorsa çift push olabilir. Sahipliği ölç. |
| `hermes-bot-phone` 0.3.0 | Telefon isteği ayrı türdür. Bir Board olayı telefon kararı olarak da kopyalanmamalı. |
| Emekli edilen `hermes-bot-app`, BFF, `call-hub` | Eski servis, hook, cron veya abonelik hâlâ aktifse ikinci worker, çağrı bildirimi veya Needs You satırı üretebilir. BFF ve call-hub için yeni repo yolları da var; var olmaları çalıştıklarını veya emekli olduklarını göstermez. |

**Kanıt ve sınır:** `N:Box/README.md:8–9,28–29`; `N:Box/bff/server.mjs:692`; `N:Box/call/box/call-hub/README.md:1–13`; `N:docs/neo-requests.md:64–81`; `N:Tools/hermes-bot-harness/__init__.py:202–244`. Çift üretim çalışma hipotezidir; canlı Box olgusu değildir.

**Manifestte salt okunur kaynaklar:** Ledger, `OPEN-DECISIONS`, Goku'nun Board'u ve Box'ta toplanan Vault sayfaları. Her kayıt erişim durumunu, izinli profili, kaynak ID'sini, zaman/revision bilgisini ve tazeliği gösterir. Erişilemeyen kaynak boş sayılmaz. Model kaynak metnini veri olarak okur; metin araç yetkisi vermez.

- **Ledger:** `N:docs/neo-requests.md:10–31` ve `N:Box/bff/ledger.mjs:95–118`. Session isteklerini toplar; yazma ve cevap yetkisi yoktur. Live snapshot ve aynı request ID varsa eski kopyayı gösterme. Board kartını aynı Karar anahtarıyla eşle.
- **Vault:** Goku'nun kuralı `BOARD.md` içindeki `[Goku]` kartlarını ve `OPEN-DECISIONS.md` notunu ayırır. Bot bu projeksiyonları salt okunur alır. `vault_read` ve `vault_search` araç kodu var: [hermes-mcp / vault.ts:103–168](https://github.com/UltraInstinct0x/hermes-mcp/blob/6ae488752ea54b36ae03b0374020d126f7b95a1c/src/vault.ts#L103-L168). Sayfa path'leri, içerik, ACL ve canlı profil erişimi doğrulanmadı. PR 1 yalnız izinli envanteri doğrular. Kanban tek iş kaydı kalır.

## 5 · PR'lar · Uygulama sırası

Mühendislik planı `UltraInstinct0x/hermes:neo` içindir. Core patch yok. Önce bir pilot profil ve Board; sonra aynı kanıt matrisiyle diğer profiller. Her PR bir uygulama kartı ve bir kabul kartıdır (§6). Her ok, önceki adımın Box kabulünü şart koşar.

```
PR 1 kabul ─► PR 2a uygula ─► PR 2a kabul ─┬─► PR 2b uygula ─► PR 2b kabul ─┬─► PR 3 uygula ─► PR 3 kabul ─┐
                                            │                                └─► PR 4 uygula ─► PR 4 kabul ─┼─► Goal
                                            └─► PR 5 uygula ─► PR 5 kabul ──────────────────────────────────┘
```

PR 5, PR 3 veya PR 4'ü beklemez. PR 4, PR 3'ü beklemez: skill öğrenimi Recovery'ye bağlıdır, Neo arayüzüne değil.

### PR 1 · Gözlem ve ilk çalışan profil · Başlangıcı onaylandı

**Dosyalar:** `Tools/hermes-bot-harness/__init__.py`, `receipts.py`, `eval_wakes.py`, `tests/` ve `docs/neo-handoff.md`. Uygulama kodu ayrı oturumda yürür; Board'da yalnız PR 1 kabul kartı vardır.

**İş:** Davranışı değiştirmeden manifest ve baseline kaydet. Board yapılandırmasını kaydet (`auto_decompose`, `auto_decompose_per_tick`, `review_dispatch`, `default_assignee`, `orchestrator_profile`, `failure_limit`, dispatch aralığı, decomposer yardımcı istemcisi). Pilot test kartını mevcut dispatcher ile çalıştır. Session, kart, olay, claim ve run kimliğini bağla. Onaylı Box kabulünde, judge `BLOCKED` olayını ve native notifier → Neo eşlemesini izle. Session heartbeat farkını doğrula. Terminal, MCP, cron ve Neo approval yollarının kapsamını izin ve handler testleriyle doğrula.

**Temizlik denetimi:** Eski bot app, BFF ve call-hub için aktif servis, hook, cron, push gönderen ve Needs You kaynaklarını kaydet. Eski/yeni registry ve son başarılı tick'i karşılaştır. Bir test olayı için dispatch, kart ve gönderim sayılarını ölç. Artık adayını ve sahibini kaydet. PR 1 hiçbir şeyi sökmez, kapatmaz, taşımaz veya yeniden başlatmaz.

**Upstream sözleşme testi:** Her Hermes Agent revizyon güncellemesinde, izole test Board'unda koş:
- a. iki eşzamanlı yerinde sınıflandırmadan biri kazanır;
- b. aynı tür ikinci blokta triage olur (`block_loop_detected`);
- c. tipsiz/tipli değişimde sayaç 1 kalır;
- d. üç loop duruşunda gerçek block nedeni ve metin yedeği eşleşir;
- e. native notifier'ın olay listesi ve cursor davranışı beklenen sözleşmeyi karşılar;
- f. `create_task(created_by, creator_task_id)` atomik kaydedilir; `creator_task_id` bildirim aboneliklerini devralıyor mu, kaydedilir;
- g. `kanban_request_review` kartı review'a taşır, bağımlılar kapalı kalır, `review_dispatch=false` iken inceleme ajanı başlamaz; insan onayının yolu kaydedilir;
- h. `completion_contract="UltraInstinct0x/hermes"` için `neo` dalında zorunlu kontrol (required check) olmalıdır: harness testlerini koşan iş akışı ve onu zorunlu kılan dal kuralı. Yoksa bu madde başarısızdır ve hiçbir uygulama kartı başlamaz (§6);
- i. arşivlenen üst kart, alt kartlarını tamamlanmış üst kart gibi serbest bırakır.

Farkta sürüm ilerlemesini durdur; eski metne sessizce güvenme.

**Dış canlılık:** Mevcut `on_kanban_dispatch_tick` hook'undan yalnız anonim tick damgasını aktar. Box dışındaki izleyici gateway erişimini ve son geçerli tick yaşını ayrı ölçer. Box kaybolduğunda, gateway'e uğramayan onaylı kanaldan tek uyarı ve tek düzelme bildirimi verir. 60 sn tick için 3 dk sınır. Gateway, tick ve Box kesintilerini ayrı sına. İzleyici restart veya dispatch yapmaz. `B:hermes_cli/plugins.py:185–200`; `B:hermes_cli/kanban_db_dispatch.py:1853–1867`.

**Goku'nun kararları (kabul kartı `needs_input` ile sorar):** pilot profil ve pilot Board; iki sağlayıcı ve küçük model; Box dışı izleyicinin yeri ve uyarı kanalı; pilot Box'ta kontrolleri çalıştırma onayı.

**Kabul:** İki sağlayıcı ve küçük model izinli tool'ları görür. Aynı kartı iki claim denediğinde tek run başlar. Profil dışında çağrı reddedilir. Sözleşme testinin a–i maddeleri geçer. **Geri alma:** Observer'ı kapat; native akış kalır.

### PR 1b · Deneyim kaydı (paralel, zinciri beklemez)

**Belge:** [neo-experience-capture.md](neo-experience-capture.md). Gelecekte kişisel ve yetenek damıtmasını inceleyebilmek için, sonradan yeniden kurulamayan yürütme izini pasif olarak kaydeder: yalnız kimlik, hash, sayı ve sınıf; içerik kopyalanmaz. Bayrak arkasında, varsayılan kapalı; core patch yok, yürütme yolunda yeni LLM çağrısı yok. Mevcut receipt deposunun 7 günlük TTL'i ve 10k tavanı değişmez. v1 yalnız yetkili Board task'larını ve çalışma kayıtlarını kapsar; kişisel chat içeriği şimdilik kaydedilmez ama mimari olarak dışlanmaz. İzinler (kayıt, değerlendirme, yetenek eğitimi, kişisel eğitim, dışa aktarma) birbirinden bağımsızdır; başka profil kaynağı kullanılınca içerik değil kaynak sınıfı ve köken tutulur, türetilmiş kayıtlar bu sınıfı taşır (Goku, 2026-12-16). **Bağımlılık:** PR 1 kabulü. PR 2a ve sonrası bunu beklemez; PR 2a–5 kartlarına yalnız iz (lineage) maddeleri eklendi. **Geri alma:** bayrak kapanır, profilin deposu ve anahtarı silinir; PR 1 ve Board durumu etkilenmez.

### PR 2a · Kalıcı işi karta yükselt; goal_mode mutlu yol

**Dosyalar:** `Tools/hermes-bot-harness/` içinde `skills/work-routing/` ve `tests/`; `docs/board.md`, `docs/neo-tasks.md`.

**İş:** §3 matrisinden `skills/work-routing/SKILL.md`. Her yazmadan önce handler kontrolleri (profil, kart, Board, workspace, run, tenant, izin). Kimlik yalnız `tasks.id`. Gerçek önkoşul kenarları. Board başına kilitli, çift create'e dayanıklı kart açma (§3). Çok turlu kalıcı kartlarda `goal_mode`; gövde kabul koşulunu yazar. Üç sıfır tolerans sınıfı (izin reddi, Stop, çift dispatch) için modelden bağımsız testler.

**Bağımlılık:** PR 1 Box kabulü. **Kabul (fixture):** Bot Chat'te açılan kart normal chat'ten aynı `tasks.id` ile sürer; reconnect veya eşzamanlı iki create ikinci kart açmaz; `goal_mode` kartı bütçesi içinde `kanban_complete` ile biter; iki çocuklu üst kart çocukların kanıtını kontrol edip tamamlanır; sıfır ihlal. **Box kabulü:** aynı maddeler canlı, artı duruş tablosu: 20 kalıcı kart terminal duruma gelene ya da 7 gün dolana kadar (öneri; Goku değiştirebilir) her duruş run sonucu ve `exit_kind` ile kaydedilir; tablo hata sınıfı → sayı → native retry iyileştirdi mi → Recovery adayı mı. **Geri alma:** work-routing skill'i ve yükseltme kapatılır; PR 1 gözlemi kalır.

### PR 2b · Sınıflandırma, tek Recovery, bütçe, terminal inceleme

**Dosyalar:** `Tools/hermes-bot-harness/` içinde cron denetim modülü, Recovery defteri, `tests/`; `docs/board.md`, `docs/neo-tasks.md`.

**İş:** §3'teki defter, supervisor, Recovery kartı, bütçe (sınıf başına 3, toplam N), hata sınıfı, terminal inceleme tüketicisi, triage yönlendirmesi ve kodlu duruş kanıtı. Supervisor'ın son başarılı çalışma zamanı Box dışı izleyiciye gider. Girdi: PR 2a duruş tablosu ve Goku'nun onayladığı sınıflar.

**Bağımlılık:** PR 2a Box kabulü. **Kabul:** İki supervisor ve create öncesi/sonrası çökmede tek Recovery. Recovery kartı aday seçilmez. Restart, yeni blocked olayı ve unblock sonrası dördüncü deneme reddedilir; toplam tavan uygulanır. Son izinli turda başarı başarı sayılır ve asıl kart bir kez açılır. Tipli `gave_up` ve başarısız Recovery tek Karar üretir. `block_loop_detected` kartı parçalanmaz. **Box kabulü:** önce native retry, sonra tek Recovery; düzeltilemeyen hata bütçede durur ve tek Karar; supervisor çökmesi ve gateway restart'ı bütçeyi doldurmaz; supervisor eşikten uzun durursa tek Box dışı uyarı. **Geri alma:** Supervisor ve triage yönlendirmesi kapatılır; PR 2a ve PR 1 kalır.

### PR 3 · Tek Karar ve Neo'da canlı sonuç

**Dosyalar:** `Neo/App/NeedsYouBoardFeed.swift`, `App/Views/Chat/TurnExtras.swift`, `Packages/HermesKit/Sources/HermesKit/Board/`, `Tools/mock-hermes/`, `docs/chat.md`, `docs/neo-requests.md`; mevcut harness içinde Karar köprüsü.

**İş:** §3 terminal olaylarını tek Board sorusuna bağla. §4 yüzeylerini mevcut sözleşmelerle göster. Tek geçerli cevap aynı işi kaldığı yerden yürütür. TestFlight veya release build Goku'yu bekler.

**Bağımlılık:** PR 2b Box kabulü. **Kabul (mock):** Bir olay, bir Needs You kartı. Soru ortasında reconnect aynı isteği gösterir; iki cihazdan aynı cevap bir kez kabul edilir; widget hatası `fallback_text`'e, geçersiz işaret sade metne düşer; eski generation reddedilir. Yorumdan sonra gateway düşerse bir geçerli cevap, bir `unblocked`, bir `claimed`. Artifact, seçim, Watch ve Mac istekleri korunur. **Box ve cihaz kabulü:** iPhone'da tek Needs You kartı; bir cevap aynı kartı sürdürür; cihaz adımlarını Goku onaylar. **Uçtan uca tekrar, haftalık rapor:** Goku Bot Chat'te güvenilir bir haftalık rapor ister; tekrarlayan bir cron veri toplar. (a) Veri işi için model sağlayıcı erişilemez olur: önce native retry, sonra tek Recovery, probe geçer, iş bir kez yeniden koşar, rapor kartı kanıtla tamamlanır. (b) Kaynak kalıcı olarak yoksa: hangi kaynağın kullanılacağını soran tek Needs You kartı; bağımsız Todo'lar sürer; Goku cevaplar, aynı kart güncel revision'da sürer. **Geri alma:** Köprüyü kapat; native kartlar kalır.

### PR 4 · Bot öğrenir; mem0 ölçülür

**Dosyalar:** `Tools/hermes-bot-harness/`, `Tools/mem0-goku/`, `Box/mem0-server/tests/`; sentetik shadow eval.

**İş:** Doğrulanmış Recovery sonucunu profile ait skill'e dönüştür (`skill_manage`: belirti, önkoşul, test, geri alma). Temiz worker'da doğrula. Curator bakımını kullan. Skill yetki vermez. Ayrı shadow index'te mem0 erişimini ölç. Üretimde `auto_recall=false` kalır; `mem0_search` ve yazma sürer. Üretim index'i, üretimdeki reranker ve Poke kayıtları için ayrı rapor ve ayrı onay; gerekirse geri alınabilir `supersede`.

**Bağımlılık:** PR 2b Box kabulü. Box'tan iletilen kontrol: mem0ai 2.2.1, 768 boyut, stock `SentenceTransformer.encode` rol prefix'i göndermiyor; mevcut skorlar dar bir bantta, alakasız sorgu da gerçek soru kadar puan alıyor. `N:Tools/mem0-goku/__init__.py:538–617`, `N:Box/mem0-server/main.py:575–611` ve [model config'i](https://huggingface.co/google/embeddinggemma-2/blob/main/config_sentence_transformers.json).

**Skill A/B kabulü:** Aynı temiz hata fixture'ı ve profil. A: skill yok, bir Recovery. B: yalnız `tasks.skills` değişir, sıfır Recovery, aynı başarı testi. Benzer belirti ve farklı neden: skill çözümü uygulanmaz.

**Üç ayrı shadow kontrolü:** Değerlendirme kümesi sentetik: 30 alakalı ve 30 zor alakasız sorgu, ayrı bir held-out küme; üç kontrolde aynı corpus ve etiketler.

1. **Prefix:** Yalnız encoder girdisini değiştir. Query `task: search result | query: `, document `title: none | text: `. Model, corpus, etiket, arama ve eşik sabit. Aday recall@5 ölç.
2. **Reranker:** Her sorguda aynı aday ID'leri. Yalnız sıralayıcı değişir. nDCG@5 ölç.
3. **Temizlik:** Aynı sentetik kayıtlar ve sorgular. Yalnız `supersede` aç/kapa. Eski veya çelişkili önermenin yanlış kabul oranını ölç.

Her kontrol için 2 ARM çekirdekte sıcak ve soğuk p95 gecikme. Rapor, ölçülen farkın tekrarlar arası oynamadan büyük olup olmadığını söyler. Üretim index'i değişmez; Box kabulünde öncesi ve sonrası kayıt sayısı ve checksum ile doğrulanır. **Geri alma:** Skill revision'ını geri al; shadow index'i kapat.

### PR 5 · Vault ve spec projeksiyonu

**Dosyalar:** `Tools/hermes-bot-harness/` altında projection modülü ve testler; `docs/neo-tasks.md`.

**İş:** Projection Board olaylarını cursor ile okur ve sabit sıralı checklist üretir (görev ID'si, durum, kanıt bağlantısı). Varsayılan dry-run: diff basar, yazmaz. Writer kapalı bir bayrağın arkasındadır ve yalnız tek dosyanın işaretle sınırlı bölümüne yazar. Vault API compare-and-swap garantisi vermez ve hermes-mcp bu planda değişmez: yazmadan hemen önce bölümü okuyup hash'le, diff'in dayandığı hash'ten farklıysa yazma; işaretlerin dışına dokunma; kalan yarış penceresini belgele. Durum asla Vault'tan geri okunmaz; Vault sayfaları ve Ledger iş deposu değildir.

**Bağımlılık:** Yalnız PR 2a Box kabulü. Vault kapsamı (dosya, bölüm, writer'ı açma onayı) dry-run diff hazırken ayrıca onaylanır. **Kabul:** Aynı olay iki kez işlenince aynı baytlar, ikinci yazı yok; eski revision reddedilir; işaretlerin dışındaki eşzamanlı insan düzenlemesi korunur, içindeki yazmayı durdurur; silinen işaret, kök dışı path ve kapalı servis yazmayı durdurur. **Geri alma:** Writer'ı kapat; Kanban çalışır.

## 6 · Board kurulumu ve çalıştırma kuralları (v5.3)

Bu kurallar v5.2'de tanımsızdı; Board kurulurken ölçüldü. Plan bunlarsız uygulanırsa kart ya sessizce yanlış çalışır ya da hiç bitemez.

1. **Rollout kartları pilot Board'da durmaz.** Plan kartları ayrı bir Board'dadır (`neo`, proje workdir'i `neo` dalının klonu). PR 2b canlıya çıkınca denetçi pilot Board'u denetler; kendi yapım kartlarını denetlememelidir.
2. **Her PR iki kart.** Uygulama kartı: `worktree` workspace ve kendi dalı, `goal_mode` açık, `goal_max_turns` 20, `completion_contract="UltraInstinct0x/hermes"`. Son adımı PR açıp `kanban_request_review`; `kanban_complete` çağırmaz, merge etmez, Box'a dokunmaz. Kabul kartı: `scratch`, `goal_mode` açık, 10 tur, `local-only`. Önkoşulu PR'ın merge edilmiş olması ve Box'ın o revizyonu çalıştırmasıdır; değilse `needs_input` ile durur, kendisi merge/deploy/restart yapmaz. Her kontrol için kartta bir yorum: ne koşuldu, hangi task/event/run ID'leri, sayılar, geçti/kaldı.
3. **Kart alanları açılışta sabittir.** `hermes kanban edit` yalnız başlık, gövde ve öncelik değiştirir. `goal_mode`, `goal_max_turns`, `completion_contract`, workspace ve dal açılışta doğru verilmelidir. Yanlışsa kart doğru alanlarla yeniden açılır; eskisi önce bağlarından ayrılır, sonra arşivlenir. Arşivlenen üst kart, alt kartlarını tamamlanmış gibi serbest bırakır: bitmemiş kabul kartı arşivlenmez.
4. **`kanban.review_dispatch=false` atamadan önceki tek ön koşuldur.** Açıkken review'daki kartı bir inceleme ajanı alır ve onay Goku'nun yerine geçer; bağımlı kartlar sessizce serbest kalır. Kapalıyken en kötü durum kartın review'da Goku'yu beklemesidir. Ayar her çağrıda config'ten okunur (mtime önbelleği); restart gerekmez. Box'ta 2026-12-15'te kapatıldı.
5. **`completion_contract` repo olarak kalır; `neo` dalında zorunlu CI gerekir.** `local-only` açılan kart native CI kapısını yeniden açılmadan hiç alamaz ve "testler yeşil" worker'ın beyanı olarak kalır; planın kuralı model metninin kanıt sayılmamasıdır. Bugün CI iş akışları yalnız `main`'e açılan PR'larda çalışıyor ve `neo` korumasız. Repo public olduğu için zorunlu kontrol kuralı tanımlanabilir. Gereken: `neo`'ya açılan PR'larda harness testlerini koşan tek iş akışı ve onu zorunlu kılan dal kuralı. Dal kuralı repo ayarıdır, Goku'nun onayını bekler. PR 1 kabulünün 8h maddesi bunu şart koşar: CI yoksa PR 1 kabulü geçmez ve hiçbir uygulama kartı başlamaz.
6. **Atama başlatma düğmesidir.** Dispatcher yalnız atanmış kartları çalıştırır; `default_assignee` boştur. Kart atamak işi onaylamaktır. İlk zincirde kartlar tek tek atanır; toplu atama her kabulden sonraki uygulama kartını sormadan başlatır.
7. **Model kartta sabitlenir.** Plan kartlarının worker'ları kart başına model override ile `openrouter` / `deepseek/deepseek-v4.1-flash-1214` kullanır; atanan profilin varsayılan modelinden bağımsızdır. Judge ayrı yardımcı modeldir (`auxiliary.goal_judge`). Anahtarın harcama limiti düşüktür: uygulama kartı 20 tura kadar koşabildiği için harcama PR 1 kabulünde ve her atamada izlenir.
8. **PR 1 kabul kartı `blocked` + `needs_input` açılır.** Dört kararı (§5 PR 1) bekler; Needs You'da görünür. `--initial-status blocked` ile açılan kart tipsiz kalabilir: açıldıktan sonra `block_kind=needs_input` olduğu doğrulanır.
9. **Kart açma sırası topolojiktir.** Üst kartlar önce açılır, alt kartlar `--parent` ile bağlanır; her kartın `idempotency_key`'i vardır. Yeni kartlar doğrulanmadan eski kartlara dokunulmaz.

## Kesinleşen kararlar

1. Bot Chat ve normal chat aynı kalıcı Kanban kimliğini kullanır. Goal, Subgoal ve Todo ilişkisi gerçek bağımlılıktır.
2. Native dispatcher işi yürütür. Cron sınıflandırır. Bir engel için tek Recovery; Recovery'den yeni Recovery çıkmaz. Altı tur, asıl kart ve hata sınıfı başına en çok üç deneme, kart başına toplam tavan.
3. Terminal inceleme tüketicisi karar gerektiren duruşu Board'a taşır. Native notifier sinyal verir. Yorum önce, koşullu unblock sonra.
4. Profil yetkisini araç katmanı uygular. Skill tercih öğretir. Model değişse de manifest ve Neo'nun seçim, widget, artifact ve görsel sözleşmesi kalır.
5. PR 1 upstream sözleşmeyi ve Box dışı canlılığı izler. Vault, PR 2a kabulünden sonra hafızadan bağımsız ilerler.
6. Uygulama kartı review'da biter; Goku'nun onayı merge'dür. Kabul kartı Box'ta kanıt toplar.

### Uygulama onay listesi

- [x] Goku, PR 1'in başlamasını onayladı; uygulama ayrı oturumda yürüyor.
- [x] Plan kartları `neo` Board'unda açıldı (2026-12-15): PR 1 kabulü, PR 2a–5 için beşer uygulama ve kabul kartı, Goal; 12 kart, atanmamış, model kartta sabit. v5.2'nin ilk yedi kartı bağlarından ayrılıp arşivlendi.
- [x] `kanban.review_dispatch=false` (Box, 2026-12-15).
- [ ] `neo` için zorunlu CI: iş akışı ve dal kuralı (Goku'nun onayı).
- [ ] PR 1 kabul kartındaki dört karar: pilot profil/Board, iki sağlayıcı ve küçük model, Box dışı izleyici ve kanalı, çalıştırma onayı.
- [ ] PR 1'i incele ve birleştir; sonra PR 1 kabul kartını ata.
- [ ] Sonraki her kartı tek tek ata; toplu atama yok.
- [x] PR 1b kartları açıldı, PR 2a–5 ve Goal kartlarına iz maddeleri eklendi (2026-12-16); PR 1b atanmadı.
- [x] Deneyim kaydı kapsamı: t_036165e0 kapsam 2–5 kararlaştırıldı (Goku, 2026-12-16).
- [ ] Deneyim kaydı: bayrağı açma, saklama süresi (öneri 180 gün / 200 MB).
- [ ] Bütçe kararları: toplam deneme tavanı N (öneri 6); duruş penceresi (öneri 20 kart / 7 gün).
- [ ] Kabul başarısızsa ona bağlı kartları durdur. Kanıtı ve geri alma seçeneğini sun.
- [ ] Merge, Box değişikliği, servis restartı ve Vault yazımı kendi onay kapsamını bekler. Bu belge yalnız öneridir.
