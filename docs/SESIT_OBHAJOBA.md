# Sešit k obhajobě: ochrana proti zneužití AI

Stav k 28. 11. 2026.

## 1. Úvod: jaký problém řešíme

StudyBuddy volá Google Gemini na 4 místech a každé volání spotřebuje kvótu našeho jediného API klíče. Bez limitu by jeden uživatel kvótu vyčerpal všem ostatním.

Kde se AI volá (jen tyhle 4 endpointy):

| Endpoint | Funkce v `routers/subjects.py` | Co AI dělá |
| --- | --- | --- |
| `POST /api/subjects` | `create_subject` | rozdělí téma na podtémata + vstupní test |
| `POST /api/subjects/upload` | `create_subject_from_files` | totéž, ale z nahraných podkladů |
| `POST /api/subtopics/{id}/lesson` | `create_lesson` | napíše výklad a kartičky |
| `POST /api/subtopics/{id}/quiz` | `create_practice_quiz` | připraví procvičovací test |

Tři hrozby, proti kterým se bráníme:

1. **Rychlé opakování** – skript s tokenem uživatele pošle stovky požadavků za minutu.
2. **Dlouhodobé čerpání** – někdo generuje pomalu, ale celý den.
3. **Obejití přes nové účty** – limit je na uživatele, tak si útočník založí další účet.

Řešení má proto tři vrstvy: limit volání AI na uživatele (za minutu a za den), strop počtu témat a doplňkový limit registrací z jedné IP adresy.

## 2. Postup krok za krokem

Změny jsem dělal v tomhle pořadí: nejdřív databáze, pak nastavení, pak logika, pak zapojení do endpointů, nakonec registrace a frontend. Každý krok má tři otázky: co, jak to funguje, proč takhle.

### Krok 1: Tabulka `AiCall` (`backend/app/models.py`)

**Co:** nová tabulka `ai_calls` se třemi sloupci: `id`, `user_id` (cizí klíč na `users.id`, `ondelete="CASCADE"`, s indexem) a `created_at` (čas volání, výchozí hodnota `utcnow`).

**Jak:** každé volání AI = jeden řádek. Kolik volání uživatel udělal, zjistím spočítáním jeho řádků za dané období.

**Proč takhle:**

- **Nová tabulka, ne nový sloupec.** Nemáme migrace. `Base.metadata.create_all` při startu doplní do existující databáze jen chybějící tabulky, nové sloupce do starých tabulek nepřidá. Nový sloupec v `users` by na Neonu shodil aplikaci.
- **Řádek za volání, ne čítač.** Čítač „volání dnes“ by se musel nulovat a neví, kdy přesně volání proběhla. Z časů jde spočítat libovolné okno (minuta i den) z jednoho zdroje.
- **Index na `user_id`** – dotaz „kolik volání má tento uživatel“ pak nemusí projít celou tabulku.
- **`ON DELETE CASCADE`** – když se smaže účet, zmizí i jeho záznamy, stejně jako u ostatních tabulek.

### Krok 2: Nastavení limitů (`config.py`, `.env.example`)

**Co:** tři nové hodnoty v třídě `Settings`: `ai_limit_per_minute = 5`, `ai_limit_per_day = 30`, `max_subjects_per_user = 20`. Do `.env.example` přibyly `AI_LIMIT_PER_MINUTE`, `AI_LIMIT_PER_DAY`, `MAX_SUBJECTS_PER_USER`.

**Jak:** pydantic-settings načte proměnné z `.env` nebo z prostředí (na Renderu z dashboardu). Když chybí, platí výchozí hodnota z kódu.

**Proč:** limity jdou změnit bez úpravy kódu (třeba před prezentací zvýšit). Hodnoty 5/30 stačí na normální učení (30 výkladů a testů denně), ale skript s nimi nic nezmůže.

### Krok 3: Modul `limits.py` – srdce řešení

**Co:** dvě funkce: `check_ai_limit(db, user)` a `check_subject_limit(db, user)`.

**Jak funguje `check_ai_limit`:**

1. Spočítá uživatelova volání za posledních 60 sekund (`select(func.count())` s podmínkou `created_at >= teď − 1 minuta`).
2. Když jich je 5 a víc → `HTTPException 429` s českou hláškou „Moc rychle za sebou…“.
3. Totéž za posledních 24 hodin, limit 30 → 429 „Dnešní limit AI je vyčerpaný…“.
4. Smaže záznamy starší než 2 dny (úklid, pro všechny uživatele).
5. Zapíše nový řádek a hned zavolá `db.commit()`. Teprve potom endpoint volá AI.

**Proč takhle:**

- **Klouzavé okno** („posledních 24 hodin“), ne kalendářní den. Limit nejde obejít čekáním na půlnoc a nemusím řešit časová pásma.
- **Zápis a commit PŘED voláním AI.** Započítá se i volání, které selže nebo vyprší. Kdybych zapisoval až po úspěchu, útočník by mohl posílat požadavky, které AI shodí, a kvótu Gemini by přesto spotřeboval. Commit hned je nutný, protože AI volání trvá až 110 s a během něj už musí ostatní požadavky záznam vidět.
- **Kód 429 Too Many Requests** je standardní HTTP kód pro „moc požadavků“. Používá ho i limit přihlášení.
- **Úklid starších než 2 dny** – nejdelší okno je 1 den, starší řádky už nic neovlivňují. Tabulka tak neroste donekonečna. Rezerva 2 dnů místo 1 je pro jistotu.
- **Kontrola minuty před dnem** – uživatel dostane přesnější hlášku („počkej chvilku“) tam, kde stačí chvíli počkat.

**Jak funguje `check_subject_limit`:** spočítá témata uživatele. Když jich je 20 a víc → `409 Conflict` s hláškou „Můžeš mít nejvýš 20 témat. Některá smaž…“. Kód 409, protože nejde o rychlost, ale o stav dat (stejně jako „účet už existuje“).

### Krok 4: Zapojení do endpointů (`routers/subjects.py`)

**Co a kde:**

| Endpoint | Pořadí kontrol |
| --- | --- |
| `create_subject` | limit témat → limit AI → AI |
| `create_subject_from_files` | limit témat → limit AI → čtení souborů → AI |
| `create_lesson` | `get_subtopic` (vlastnictví) → limit AI → AI |
| `create_practice_quiz` | `get_subtopic` (vlastnictví) → limit AI → AI |

Cesta požadavku (každá kontrola, která neprojde, požadavek hned ukončí):

```
Přihlášený uživatel? (JWT) ─────────── ne → 401
        ↓
Vlastní podtéma? (výklad, test) ────── ne → 404
        ↓
Méně než 20 témat? (nové téma) ─────── ne → 409 „smaž některé téma“
        ↓
Méně než 5 volání za minutu? ───────── ne → 429 „počkej chvilku“
        ↓
Méně než 30 volání za 24 hodin? ────── ne → 429 „zkus to zítra“
        ↓
Zápis do ai_calls + commit PŘED AI  (+ smazat záznamy starší než 2 dny)
        ↓
Volání Gemini (ai.py)               (i když selže, už je započítané)
        ↓
Uložit výsledek a vrátit 200 / 201
```

**Proč toto pořadí:**

- **Limit témat před limitem AI** – když má uživatel 20 témat, požadavek se odmítne a nespotřebuje mu ze dnešního limitu AI.
- **U nahrávání limity úplně na začátku** – čtení PDF a PowerPointu taky zatěžuje server. Odmítnutý požadavek soubory vůbec nečte.
- **U výkladu a testu nejdřív `get_subtopic`** – když někdo zkouší cizí ID, dostane 404 a nic se mu nezapočítá. Kontrola vlastnictví vždy před vším ostatním.
- **Limit v endpointu, ne v `ai.py`** – modul `ai.py` neví nic o databázi ani uživatelích, jen volá Gemini. Rozdělení odpovědností zůstává čisté.

### Krok 5: Limit počtu témat

Je součástí kroku 3 a 4 (`check_subject_limit`). **Proč vůbec:** každé téma = volání AI a data v databázi (podtémata, testy, podklady až 200 000 znaků). Neon zdarma má omezené místo. Hláška uživateli řekne, co má udělat: smazat stará témata. Po smazání jde hned založit nové.

### Krok 6: Limit registrací (`routers/auth.py`)

**Co:** nejvýš 5 úspěšných registrací za hodinu z jedné IP adresy. Ukládá se v paměti ve slovníku `_REGISTERED`, stejně jako existující `_FAILED` pro přihlášení.

**Jak:** slovník IP → fronta (`deque`) časů registrací. Při každé registraci funkce `_check_rate_limit` vyhodí z fronty časy starší než hodina. Zbude-li jich 5, vrátí 429. Po úspěšném vytvoření účtu se přidá nový čas.

**Proč takhle:**

- **Zobecnil jsem `_check_rate_limit`** – dřív uměla jen přihlášení, teď dostane úložiště, limit, okno a hlášku. Jedna funkce pro oba limity, žádný zkopírovaný kód.
- **Počítají se jen úspěšné registrace** – překlep v e-mailu nebo „účet už existuje“ (409) se nepočítá.
- **`time.monotonic()`**, ne běžný čas – nemění se při změně systémových hodin.
- **5 za hodinu, ne méně** – celá třída ve škole sdílí jednu veřejnou IP. Příliš přísný limit by zablokoval spolužáky.
- **Jen doplňková ochrana** – v paměti znamená, že restart serveru ji vynuluje. Hlavní ochranou jsou limity AI v databázi.
- **Skutečná IP na Renderu** – server stojí za proxy. Díky `--proxy-headers` v `render.yaml` vidí IP návštěvníka, ne proxy.

### Krok 7: Frontend – hláška jako toast

**Co jsem ověřil:** `lib/api.js` při každé chybě (i 429) vezme z odpovědi pole `detail` a vyhodí `ApiError` s českou hláškou. Toast sám neukazuje – o zobrazení rozhoduje stránka. Procvičovací test a přegenerování výkladu už toast měly.

**Co jsem doplnil:** toast (`toast(err.message, "error")` z `lib/dom.js`) i tam, kde byl jen červený text: nové téma (`new.astro`), první výklad (`lesson.astro`) a přihlášení/registrace (`AuthForm.astro`). Červený text zůstává, toast je navíc.

**Proč `api.js` neměním:** je to jediné místo komunikace s backendem a jen převádí chyby. Kdyby ukazoval toasty sám, na stránkách s vlastním chybovým textem by se hláška objevila dvakrát nekontrolovaně.

## 3. Testy (`backend/tests/test_limits.py`)

Všech 64 testů prošlo (`pytest`), z toho 5 nových. Skutečné Gemini se nikdy nevolá.

**Jak se vyhýbáme Gemini:** fixture `fake_ai` z `test_learning.py` nahradí funkce `ai.generate_plan`, `generate_lesson` a `generate_quiz` falešnými, které hned vrátí pevná data (monkeypatch). `conftest.py` navíc nastaví prázdný `GEMINI_API_KEY` a databázi v paměti, takže každý test začíná s čistou DB.

| Test | Co ověřuje |
| --- | --- |
| `test_minute_limit` | 5 témat projde, 6. dostane 429. Limit platí i pro výklad. Jiný uživatel má vlastní limit. |
| `test_day_limit` | Do DB vložím 29 volání před 2 hodinami a 1 před 3 dny. 30. volání projde, 31. dostane 429. Záznam starý 3 dny úklid smazal. |
| `test_subject_limit` | S limitem 2 témata třetí téma (i nahrané ze souboru) dostane 409. Odmítnutí nespotřebuje volání AI. Po smazání tématu jde založit nové. |
| `test_register_limit` | 5 registrací z jedné IP projde, 6. dostane 429. |
| `test_failed_register_not_counted` | 6 pokusů o existující e-mail (409) se do limitu nepočítá. |

**Další detaily, které je dobré umět vysvětlit:**

- **Změna limitů v testu** – fixture `limits` přes `monkeypatch.setattr` změní hodnotu v `get_settings()` jen pro daný test. Po testu se vrátí zpět.
- **Denní limit bez čekání 24 hodin** – staré záznamy vložím přímo do DB s posunutým `created_at`. Test tak trvá zlomek sekundy.
- **Čištění paměti** – `_REGISTERED` je v paměti procesu a přežilo by mezi testy. `conftest.py` ho proto před každým testem vymaže, stejně jako `_FAILED`.
- **Helper `register()`** z `conftest.py` zaregistruje uživatele a vrátí hlavičku s tokenem.

## 4. Slabiny a známá omezení

Žádná ochrana není dokonalá. U obhajoby působí lépe, když slabiny řekneš sám a vysvětlíš, proč jsou pro tento projekt přijatelné.

| Slabina | Proč je to tak | Jak by se to řešilo ve velkém |
| --- | --- | --- |
| Souběžné požadavky (race condition): dva přesně ve stejnou chvíli mohou oba projet | Oba spočítají 4 volání dřív, než kterýkoli zapíše páté. Limit se překročí o 1–2 volání. | Zamknutí řádku uživatele (`SELECT … FOR UPDATE`) nebo Redis s atomickým `INCR` |
| Limit registrací je jen v paměti | Restart serveru ho vynuluje, víc instancí serveru by ho nesdílelo | Ukládat do DB nebo Redisu |
| Limit registrací jde obejít změnou IP (VPN, mobilní data) | IP adresa není identita | CAPTCHA, ověření e-mailu |
| Ve škole sdílí třída jednu IP | 6. spolužák se za hodinu nezaregistruje | Proto je limit 5, ne 1–2; učitel může žáky registrovat postupně |
| Nepovede-li se AI, volání se stejně započítá | Záměrné, jinak by šel limit obejít | – (je to vlastnost, ne chyba) |

Hlavní ochrana (limity AI) je v databázi, takže přežije restart i uspání serveru na Renderu.

## 5. Otázky od komise a odpovědi

**Proč jste limity vůbec řešil?** Každé volání Gemini spotřebuje kvótu našeho API klíče. Jeden uživatel nebo skript by ji mohl vyčerpat a aplikace by přestala fungovat všem.

**Proč jste zapsal volání do DB ještě před voláním AI?** Aby se započítalo i volání, které selže. Gemini kvótu spotřebuje tak jako tak. Jinak by šel limit obejít požadavky, které AI úmyslně shodí.

**Proč jste nepřidal sloupec „počet volání“ do tabulky uživatelů?** Nemáme migrace a `create_all` přidá jen nové tabulky, ne sloupce. Navíc z jednotlivých časů spočítám minutové i denní okno, z čítače ne.

**Co je klouzavé okno?** Počítám volání za posledních 60 sekund a posledních 24 hodin od teď. Na rozdíl od kalendářního dne nejde limit obejít tím, že počkám na půlnoc.

**Nebude tabulka `ai_calls` růst donekonečna?** Ne. Při každém povoleném volání se smažou záznamy starší než 2 dny. Při 30 voláních denně na uživatele je v tabulce nejvýš 60 řádků na uživatele.

**Proč kód 429 a ne 403?** 429 Too Many Requests znamená „moc požadavků, zkus to později“. 403 znamená „nemáš oprávnění“, a to není pravda. U limitu témat je 409 Conflict, protože jde o stav dat, ne o rychlost.

**Co se stane, když někdo zkusí vygenerovat výklad k cizímu podtématu?** Nejdřív běží kontrola vlastnictví `get_subtopic`. Vrátí 404 a do limitu se nic nezapočítá.

**Proč není limit přímo v `ai.py`?** `ai.py` jen komunikuje s Gemini a nezná databázi ani uživatele. Limit patří k uživateli, takže je v endpointu. Každý modul má jednu odpovědnost.

**Proč je limit registrací jen v paměti?** Je to doplňková ochrana proti zakládání hromady účtů. Hlavní ochrana je v databázi. V paměti je to jednoduché a stejné jako u existujícího limitu přihlášení.

**Jak server zná skutečnou IP, když běží za proxy na Renderu?** Uvicorn se spouští s `--proxy-headers`. Čte IP z hlavičky `X-Forwarded-For`, kterou proxy Renderu nastaví.

**Jak to otestujete bez čekání 24 hodin a bez placení za AI?** AI nahradí fixture `fake_ai`. Denní limit testuji tak, že do DB vložím záznamy s časem posunutým o 2 hodiny dozadu.

**Jak se uživatel dozví, že narazil na limit?** Backend pošle českou hlášku v poli `detail`. `api.js` z ní udělá `ApiError` a stránka ji zobrazí jako toast (a u formulářů i červeně pod nimi).

**Jde limit obejít?** Limit AI je na účet. Nové účty brzdí limit registrací. Ten jde obejít změnou IP, proto je jen doplňkový. Další krok by byl CAPTCHA nebo ověření e-mailu.

## 6. Tahák k odříkání

> Aby jeden uživatel nevyčerpal kvótu Gemini všem, přidal jsem limity. Každé volání AI se zapíše jako řádek do nové tabulky `ai_calls`. Před každým voláním spočítám, kolik jich uživatel měl za poslední minutu a za posledních 24 hodin. Je-li to 5, resp. 30 a víc, vrátím 429 s českou hláškou. Záznam ukládám a commituju ještě před voláním AI, aby se počítala i neúspěšná volání. Záznamy starší než 2 dny mažu. Navíc může mít uživatel nejvýš 20 témat a z jedné IP vznikne nejvýš 5 účtů za hodinu. Limity jsou v `.env`, všechno pokrývají testy bez skutečného AI.

**Čísla, která musíš umět nazpaměť:**

| Limit | Hodnota | Kde | Odpověď při překročení |
| --- | --- | --- | --- |
| Volání AI za minutu | 5 | DB (`ai_calls`) | 429 |
| Volání AI za 24 hodin | 30 | DB (`ai_calls`) | 429 |
| Témat na uživatele | 20 | DB (`subjects`) | 409 |
| Registrací z IP za hodinu | 5 | paměť (`_REGISTERED`) | 429 |
| Neúspěšných přihlášení z IP za 10 min | 8 | paměť (`_FAILED`, už dřív) | 429 |
| Úklid záznamů | starší než 2 dny | při povoleném volání | – |

**Soubory, které jsem změnil:** `models.py` (tabulka `AiCall`), `config.py` + `.env.example` (limity), nový `limits.py`, `routers/subjects.py` (zapojení), `routers/auth.py` (registrace), `tests/conftest.py` + nový `tests/test_limits.py`, na frontendu `new.astro`, `lesson.astro`, `AuthForm.astro` (toast).

## 7. Administrace: admin, přehled uživatelů a přístup bez limitů

Admin vidí na stránce `/admin` všechny uživatele, kdo je právě online a kolik kdo používá AI. Sám nemá žádné limity a může je vypnout i jiným.

### Krok 8: Kdo je admin (`config.py`, `models.py`)

**Co:** proměnná `ADMIN_EMAILS` (e-maily oddělené čárkou). Vlastnost `User.is_admin` vrátí `True`, když je e-mail uživatele v tomto seznamu.

**Proč takhle:**

- **Admin není v databázi** – adminem se nejde stát přes API ani chybou v kódu, jen změnou nastavení serveru. To může jen ten, kdo má přístup k Renderu nebo k `.env`.
- **Žádný e-mail natvrdo v kódu** – kód je na GitHubu a e-mail je osobní údaj.
- **Nový sloupec by nefungoval** – stále nemáme migrace.

### Krok 9: Přístup bez limitů (tabulka `UnlimitedAccess`)

**Co:** nová tabulka `unlimited_access` (`user_id` unikátní, `granted_by_id` = který admin přístup dal, `created_at`). Existuje řádek = uživatel nemá limity. Smazání řádku = limity zpět. Vlastnost `User.unlimited` = admin NEBO má tento řádek.

**Jak:** `check_ai_limit` i `check_subject_limit` v `limits.py` na začátku zkontrolují `user.unlimited` a limity přeskočí. Volání AI se ale zapíše i těmto uživatelům, aby admin viděl, kolik kdo AI používá.

**Proč takhle:** jedno místo (`user.unlimited`) rozhoduje o limitech v celé aplikaci. `granted_by_id` má `ON DELETE SET NULL` – když se smaže účet admina, přístup uživateli zůstane.

### Krok 10: Endpointy pro admina (`routers/admin.py`, `deps.py`)

| Endpoint | Co dělá |
| --- | --- |
| `GET /api/admin/users` | seznam uživatelů: jméno, e-mail, registrace, počet témat, volání AI za 24 h, XP, online, přístup |
| `PUT /api/admin/users/{id}/unlimited` | zapne nebo vypne uživateli přístup bez limitů |

Navíc `POST /api/admin/unlimited` s tělem `{"email": …}`: admin napíše e-mail do formuláře na stránce `/admin` a uživatel dostane přístup bez limitů. Když e-mail neexistuje, vrátí 404 „Ať se nejdřív zaregistruje“. Oba endpointy používají stejnou funkci `_set_unlimited`.

**Bez limitů ≠ admin.** Uživatel bez limitů nemá žádné omezení, ale do administrace se nedostane (403) a další lidi přidávat nemůže. Přidělovat přístup smí jen admin z `ADMIN_EMAILS`, takže kontrolu má pořád jen jeden člověk. Ověřuje to test `test_grant_by_email`.

**Ochrana:** závislost `get_admin_user` v `deps.py`. Nepřihlášený dostane 401, přihlášený ne-admin 403. Odkaz „Admin“ v menu se ostatním skryje, ale skutečnou kontrolu dělá vždy backend – skrytí tlačítka není zabezpečení.

**Heslo se nikdy neposílá** – ani admin nevidí heslo nebo jeho hash. V databázi je jen Argon2 hash (otisk), ze kterého heslo zpět získat nejde.

**Rychlost:** počty témat a volání se počítají jedním dotazem s `GROUP BY` pro všechny uživatele, ne zvlášť pro každého (to by byl problém N+1 dotazů).

### Krok 11: Kdo je online (`deps.py`)

**Co:** slovník `LAST_SEEN` (id uživatele → čas posledního požadavku) v paměti serveru. Zapisuje ho `get_current_user` při každém přihlášeném požadavku. Online = poslední požadavek před méně než 5 minutami.

**Proč takhle:** JWT token si server nikde neukládá, takže „přihlášený“ nejde zjistit přímo – token platí 7 dní, i když je prohlížeč zavřený. Proto měřím poslední aktivitu. V paměti, protože zápis do databáze při každém požadavku by aplikaci zpomalil. Po restartu serveru se vše vynuluje, což nevadí: po restartu opravdu nikdo online není.

### Krok 12: Stránka `/admin` (frontend)

`admin.astro` načte `/api/auth/me` (ověří, že jsem admin) a pak `/api/admin/users`. Nahoru dá souhrn (počet uživatelů, online, volání AI) a pod něj tabulku. Zaškrtnutí „bez limitů“ pošle `PUT` a zobrazí toast. Když požadavek selže, zaškrtnutí se vrátí zpět.

### Testy (`tests/test_admin.py`, 7 testů, celkem 71 testů prošlo)

- `/api/auth/me` vrací `is_admin` a `unlimited`.
- Ne-admin dostane 403, nepřihlášený 401.
- Admin vidí počty témat, volání AI, online stav. Heslo v odpovědi není.
- Admin nemá limity (4 témata při limitu 2).
- Uživatel s přiděleným přístupem projde limitem, po odebrání zase dostane 429.
- Adminovi nejde přístup odebrat (409), student si ho nemůže dát sám (403), neexistující uživatel 404.

### Otázky k administraci

**Proč není admin sloupec v databázi?** Nemáme migrace a hlavně: adminem se nejde stát žádnou cestou přes aplikaci, jen nastavením serveru.

**Vidíte hesla uživatelů?** Ne. V databázi je jen Argon2 hash (otisk) a API ho nevrací ani adminovi.

**Jak poznáte, kdo je přihlášený?** Přesně nijak, JWT je bezstavový. Měřím poslední aktivitu: kdo poslal požadavek za posledních 5 minut, je online.

**Stačí skrýt odkaz Admin?** Ne. Odkaz je jen pohodlí, ochranu dělá backend (`get_admin_user` → 403).

**Tahák:** Admin je každý, jehož e-mail je v `ADMIN_EMAILS` na serveru. Admin a uživatelé v tabulce `unlimited_access` nemají limity. Na stránce `/admin` vidím všechny uživatele, kolik používají AI a kdo byl aktivní za posledních 5 minut, a jedním zaškrtnutím dám komukoli přístup bez limitů.

## 8. Smazání uživatele a zapomenuté heslo

### Krok 13: Admin smaže uživatele (`DELETE /api/admin/users/{id}`)

**Co:** na stránce `/admin` je u každého uživatele (kromě admina) tlačítko **Smazat**. První klik se zeptá „Opravdu smazat?“, druhý do 4 sekund účet opravdu smaže.

**Jak:** backend smaže řádek v `users` a databáze sama smaže všechno, co k němu patří – témata, podtémata, testy, výklady, kartičky, podklady, záznamy o AI, členství ve třídách. Zajišťuje to `ON DELETE CASCADE` na cizích klíčích. Třídy, kde byl uživatel jediným učitelem, se smažou taky, protože bez učitele by je nikdo nespravoval. Žákům v nich zůstanou jejich vlastní témata.

**Proč takhle:**

- **Kaskáda v databázi** – nemusím v kódu ručně mazat každou tabulku a nic se nezapomene. Bez kaskády by v databázi zůstala „osiřelá“ data.
- **Admina smazat nejde (409)** – aby se admin omylem nesmazal sám a aplikace nezůstala bez správce.
- **Dvě kliknutí** – mazání nejde vrátit, takže chráním proti překliknutí.
- **Starý token přestane fungovat** – po smazání `get_current_user` uživatele nenajde a vrátí 401.

### Krok 14: Zapomenuté heslo (`/forgot` → e-mail → `/reset`)

**Jak to probíhá:**

1. Na přihlášení klikne uživatel na **Zapomněl jsem heslo** a napíše e-mail (`POST /api/auth/forgot`).
2. Backend vygeneruje náhodný token (`secrets.token_urlsafe(32)` = 256 bitů náhody) a uloží si jen jeho **SHA-256 otisk** s platností 1 hodina.
3. Na e-mail pošle odkaz `…/reset?token=…` přes Gmail (SMTP se šifrováním STARTTLS).
4. Uživatel otevře odkaz, napíše nové heslo dvakrát (`POST /api/auth/reset`).
5. Backend najde otisk tokenu, zkontroluje platnost, uloží nové heslo (Argon2 hash), token smaže a uživatele rovnou přihlásí.

**Bezpečnostní rozhodnutí (na tohle se komise ráda ptá):**

| Rozhodnutí | Proč |
| --- | --- |
| Odpověď je vždy stejná, ať účet existuje nebo ne | Jinak by šlo zkoušením e-mailů zjistit, kdo má účet (tzv. enumerace účtů) |
| E-mail se posílá na pozadí (`BackgroundTasks`) | Odeslání trvá 1–2 s. Kdyby se čekalo, podle rychlosti odpovědi by šlo poznat, jestli účet existuje |
| V DB je jen otisk tokenu, ne token | Kdo by ukradl databázi, odkazy z ní nesestaví – stejný princip jako u hesel |
| Odkaz platí 1 hodinu a jen jednou | Starý odkaz v e-mailu nejde zneužít později |
| Nová žádost zruší starší odkazy | Platí vždy jen ten nejnovější odkaz |
| Max. 5 žádostí za hodinu z jedné IP | Nejde zahltit cizí schránku e-maily |
| Gmail „heslo aplikace“ v `.env` / na Renderu | Do kódu ani na GitHub se heslo nikdy nedostane |

**Proč SHA-256 a ne Argon2 u tokenu?** Argon2 je záměrně pomalý, protože hesla vymýšlejí lidé a dají se hádat. Token je 256 bitů náhody – uhodnout ho nejde, takže stačí rychlý SHA-256 a token jde v databázi rovnou vyhledat.

**Online přes Brevo:** Render na bezplatném plánu blokuje SMTP porty (chyba „Network is unreachable“). Proto backend umí posílat e-maily i přes **Brevo** – e-mailovou službu s HTTPS API (stejný protokol jako web, ten Render neblokuje). Když je nastavené `BREVO_API_KEY`, použije se Brevo, jinak Gmail přes SMTP. Odesílatel musí být v Brevo ověřený, aby e-maily nekončily ve spamu a nešlo se vydávat za cizí adresu.

**Bez nastaveného e-mailu** (vývoj na vlastním počítači) se e-mail neposílá a odkaz se vypíše do terminálu, kde běží backend.

**Původní slabina (vyřešená v kroku 25):** po změně hesla zůstávala platná stará přihlášení (JWT) až do vypršení (7 dní). Teď je server po resetu hesla odmítne – viz tabulka `token_resets`.

### Testy (`tests/test_password_reset.py` 4 testy, `test_admin.py` +1, celkem 76 testů prošlo)

- Stejná odpověď pro existující i neexistující e-mail, e-mail dostane jen existující účet.
- Celý průchod: žádost → token z e-mailu → nové heslo funguje, staré ne, odkaz podruhé nefunguje.
- Starší odkaz po nové žádosti neplatí, odkaz po hodině vyprší.
- Krátké heslo (422), 6. žádost za hodinu (429).
- Admin smaže uživatele: zmizí jeho témata i třída, kde byl jediným učitelem, starý token vrací 401. Admina smazat nejde (409), ne-admin nemůže mazat (403).
- E-maily se v testech neposílají – funkce `send_email` se nahradí seznamem „odeslaných“ zpráv.

### Otázky

**Můžete zjistit heslo uživatele, když ho zapomene?** Ne. V databázi je jen Argon2 hash a ten nejde převést zpátky na heslo. Uživatel si proto nastaví nové přes odkaz z e-mailu.

**Co když někdo zadá cizí e-mail?** Odkaz přijde majiteli schránky, ne jemu. Útočník se dozví jen obecnou hlášku, ze které nepozná ani to, jestli účet existuje.

**Tahák:** Zapomenuté heslo: uživatel zadá e-mail, backend uloží otisk náhodného tokenu platného hodinu a pošle odkaz přes Gmail. Odpověď je vždy stejná, aby nešlo zjistit, kdo má účet. Odkaz jde použít jen jednou. Admin může uživatele smazat a databáze kaskádou smaže všechna jeho data.

## 9. Kartičky jen z vybraných témat a přidání podkladů k tématu

### Krok 15: Výběr témat u opakování kartiček

**Problém:** na stránce Opakování byly kartičky ze všech témat najednou. Kdo se zítra píše z biologie, nechce mezi tím opakovat dějepis.

**Co:** po otevření Opakování se ukáže seznam témat s počtem kartiček na dnešek. Student zaškrtne, co chce, a opakuje jen to. Volba se pamatuje na příště. V detailu tématu je tlačítko **Opakovat kartičky**, které rovnou spustí jen toto téma.

**Jak:**

1. Backend: `GET /api/review` umí parametr `subject_id` (i víckrát: `?subject_id=1&subject_id=3`). Do dotazu se přidá podmínka `Subject.id IN (…)`.
2. Podmínka `Subject.user_id == user.id` v dotazu zůstává vždy. Kdo pošle ID cizího tématu, nedostane nic – žádná kartička cizího uživatele se nemůže objevit.
3. Odpověď navíc obsahuje `subjects` = všechna témata uživatele s počtem kartiček na dnes. Spočítá je **jeden** dotaz s `GROUP BY` (ne zvlášť dotaz pro každé téma).
4. Frontend (`review.astro`) z toho vykreslí zaškrtávátka. Výběr uloží do `localStorage` prohlížeče.
5. Když má kartičky jen jedno téma, výběr nedává smysl a opakování začne rovnou.

**Proč takhle:**

- **Bez parametru se chová jako dřív** – přehled na hlavní stránce (`index.astro`) dál počítá kartičky ze všech témat a nic se nerozbilo.
- **Filtr na serveru, ne v prohlížeči** – kartičky se posílají po 30. Kdyby se filtrovalo až v prohlížeči, mohlo by v dávce být 30 kartiček z jiného tématu a z vybraného žádná.
- **Volba v `localStorage`, ne v databázi** – je to jen pohodlí jednoho prohlížeče, nepotřebuje nový sloupec (na Neonu nejde přidávat sloupce bez migrací).

### Krok 16: Přidání podkladů k existujícímu tématu

**Problém:** podklady šly nahrát jen při zakládání tématu. Když student dostal ve škole další zápisky ke stejné látce, musel zakládat nové téma.

**Co:** v detailu tématu je tlačítko **Přidat podklady** (soubory, vyfocení, galerie – stejně jako u nového tématu). AI se podívá, co už v plánu je, a nové učivo přidá jako nová podtémata na konec. Dosavadní výklady, kartičky ani úspěšnost se nezmění.

**Jak:**

1. Nový endpoint `POST /api/subjects/{id}/materials`. Nejdřív `get_subject` – cizí téma vrátí 404 a do limitu AI se nic nezapočítá. Pak `check_ai_limit`.
2. Čtení souborů (PDF, Word, PowerPoint, fotky přes AI) jsem vytáhl do společné funkce `_read_files`, kterou používá zakládání tématu i přidávání. Kód není dvakrát.
3. Kontrola místa: všechny podklady tématu dohromady mají limit `MAX_TEXT_CHARS`. Nové se zkrátí do zbývajícího místa (`fit_materials`). Když místo není, vrátí se 422 „Téma už má maximum podkladů“.
4. Nová funkce `ai.extend_plan` pošle AI **názvy stávajících podtémat** a **jen nové podklady**. AI vrátí 0 až 5 podtémat, která v plánu chybí.
5. Kontrola odpovědi AI (`check`): zahodí prázdné názvy a podtémata, která už existují (bez ohledu na velká/malá písmena), a hlídá strop 15 podtémat na téma.
6. Uloží se nové řádky do tabulky `materials` a nová podtémata s pořadím za posledním.
7. Funguje to i u tématu, které vzniklo jen z názvu. Jakmile má podklady, `Subject.material_text` už není prázdný a další výklady a testy se dělají jen podle podkladů.

**Proč takhle:**

- **Jen nová podtémata, žádný nový plán** – kdyby AI vytvořila celý plán znovu, ztratila by se úspěšnost, výklady a kartičky u starých podtémat.
- **AI dostane jen nové podklady** – je to levnější a rychlejší, staré učivo už plán pokrývá. Pro výklady a testy se ale používají všechny podklady dohromady.
- **Prázdný výsledek je v pořádku** – když nové zápisky jen doplňují stávající podtéma, podklady se uloží a další výklad toho podtématu je využije.
- **Žádná nová tabulka ani sloupec** – podklady jdou do existující tabulky `materials`, takže na Neonu se nic nerozbije.
- **Na frontendu** jsem výběr souborů a zmenšování fotek přesunul do `lib/files.js`, aby ho používala stránka nového tématu i detail tématu.

### Testy (`tests/test_review.py` 4 testy, `test_materials.py` +6, `test_ai.py` +2, celkem 96 testů prošlo)

- Bez výběru se opakuje vše a počty u témat sedí. Filtr jednoho i více témat vrátí jen jejich kartičky. Cizí téma ve filtru nevrátí nic.
- Přidání podkladů: nová podtémata na konci, AI dostala jen nové podklady a seznam starých podtémat, starý výklad a kartičky zůstaly, další výklad pracuje se všemi podklady.
- Přidání k tématu z názvu, AI nic nepřidala (podklady se stejně uloží), cizí téma 404 bez započtení do limitu, plné téma 422, moc málo textu 422.
- `extend_plan`: zahodí duplicity a prázdné názvy, hlídá strop 15. U plného plánu se AI vůbec nevolá.

### Otázky

**Proč se nová podtémata nezařadí doprostřed plánu?** Pořadí starých podtémat se nemění, aby student neztratil přehled. Plán se stejně řadí podle toho, co mu jde nejméně, takže nová (netestovaná) podtémata nezapadnou.

**Nemohla by AI přidat podtéma, které už existuje?** Může to zkusit, ale kontrola v `check` ho podle názvu zahodí. Zadání navíc AI výslovně říká, ať stávající podtémata neopakuje.

**Proč není výběr témat uložený v databázi?** Je to jen pohodlí v jednom prohlížeči. Kdyby se ztratil, zaškrtnou se všechna témata a nic se nerozbije.

**Tahák:** U opakování si student zaškrtne témata a backend díky filtru `subject_id` vrátí jen jejich kartičky – cizí ID nic nevrátí, protože dotaz vždy hlídá vlastníka. K tématu jde přidat další podklady: AI dostane názvy stávajících podtémat a jen nové podklady a vrátí jen ta podtémata, která chybí. Ta se přidají na konec a nic starého se nezmění.

## 10. Výklad ověřený na webu (zdroje z Googlu)

### Krok 17: Vyhledávání Google u výkladu

**Problém:** cíl č. 3 v README zněl „doplňovat chybějící informace vyhledáváním na webu“ a jako jediný nebyl hotový. U tématu bez podkladů AI psala výklad jen z toho, co si „pamatuje“. Mohla se splést a student neměl jak si to ověřit.

**Co:** když téma nemá nahrané podklady, AI si při psaní výkladu fakta ověří vyhledáváním Google. Pod výklad se připojí sekce **Zdroje z webu** s odkazy na stránky, které AI opravdu použila. Odkazy se otevírají v nové záložce. U výkladu je poznámka „Fakta ve výkladu AI ověřila na webu“.

**Jak:**

1. `ai._config(..., search=True)` přidá do požadavku na Gemini nástroj `google_search`. Gemini samo rozhodne, co vyhledá, a vrátí výklad ve stejném JSON formátu jako dřív.
2. Vedle odpovědi Gemini posílá `grounding_metadata` – seznam stránek, ze kterých čerpalo. Funkce `_web_sources` z nich vezme název a adresu, vyhodí duplicity a nechá nejvýš 8.
3. `generate_lesson` zdroje připojí na konec výkladu jako Markdown (`### Zdroje z webu`, odrážky s odkazy).
4. Když model vyhledávání odmítne (chyba 400), `_try_model` hned zkusí ten samý model bez vyhledávání. Výklad tak vznikne vždycky, jen bez zdrojů.
5. V `.env` jde vyhledávání vypnout: `AI_WEB_SEARCH=false`.
6. Frontend: v `dom.js` hook DOMPurify přidá odkazům `target="_blank"` a `rel="noopener noreferrer"`.

**Proč takhle:**

- **Jen u témat bez podkladů** – u podkladů platí pravidlo „jen z podkladů“, student se zkouší přesně podle svých zápisků. Web by tam přidal informace, které učitel neprobíral.
- **Jen u výkladu, ne u testů** – výklad je místo, kde se učivo vysvětluje, a tam mají smysl zdroje. Testy vychází z podtémat a každé vyhledávání stojí čas a kvótu.
- **Zdroje jako součást Markdownu, ne nová tabulka** – nic se nemění v databázi (na Neonu nic nerozbiju) a při novém vygenerování výkladu se zdroje automaticky přepíšou s ním.
- **Zdroje bere program, ne AI** – kdybych AI nechal odkazy napsat do textu, mohla by si nějaký vymyslet. Adresy z `grounding_metadata` jsou stránky, které Google opravdu vrátil.
- **Záloha bez vyhledávání** – student nesmí kvůli vyhledávání přijít o výklad.

### Testy (`tests/test_ai.py` +6, celkem 102 testů prošlo)

- Téma bez podkladů: požadavek obsahuje vyhledávání, výklad končí sekcí zdrojů, duplicitní adresa je jen jednou, hranaté závorky v názvu nerozbijí odkaz.
- Téma s podklady, vypnuté `AI_WEB_SEARCH` a starý model `gemini-2*`: žádné vyhledávání.
- Chyba 400 s vyhledáváním: druhý pokus stejným modelem bez vyhledávání a bez čekání.
- Odpověď bez zdrojů: žádná prázdná sekce.

### Otázky

**Jak víte, že zdroje nejsou vymyšlené?** AI je nepíše. Gemini vrací seznam stránek, které při vyhledávání skutečně použilo, a ten zpracuje můj kód.

**Proč u podkladů nevyhledáváte?** Student se učí na zkoušku podle svých zápisků. Informace z webu by se mohly lišit od toho, co učitel vykládal.

**Co když dojde kvóta vyhledávání?** Gemini vrátí chybu, aplikace zkusí výklad bez vyhledávání. Natrvalo jde vyhledávání vypnout v `.env`.

**Tahák:** U témat bez podkladů Gemini při psaní výkladu vyhledává na Googlu. Seznam použitých stránek z `grounding_metadata` připojím pod výklad jako odkazy. U podkladů se nevyhledává, aby výklad seděl na zápisky. Když vyhledávání selže, výklad vznikne bez něj.

## 11. Úkoly pro třídu

### Krok 18: Učitel zadá třídě téma jako úkol

**Problém:** učitel ve třídě jen přihlížel – viděl výsledky žáků, ale nemohl jim nic zadat. Každý žák si musel téma založit sám a každý dostal od AI jiná podtémata a jiný test, takže výsledky nešly porovnat.

**Co:** učitel si připraví téma (z názvu nebo ze svých podkladů) a v detailu třídy ho **zadá jako úkol** – s nepovinným termínem a pokyny. Žák úkol vidí v detailu třídy i na přehledu (sekce „Úkoly od učitele“) a tlačítkem **Začít** dostane vlastní kopii tématu. Učitel u každého úkolu vidí, kolik žáků ho začalo a splnilo, a po rozkliknutí stav každého žáka (nezačato / rozpracováno / splněno) se zvládnutím.

**Jak:**

1. Dvě nové tabulky: `assignments` (třída, téma učitele, pokyny, termín, kdo zadal) a `assignment_starts` (žák úkol začal → odkaz na jeho kopii tématu, každý žák jen jednou díky `UniqueConstraint`).
2. `POST /api/groups/{id}/assignments` – jen učitel (`get_membership(..., teacher=True)`) a jen z **vlastního** tématu (`get_subject` → cizí téma 404). Stejné téma dvakrát → 409.
3. `POST /api/groups/{id}/assignments/{aid}/start` – jen žák. Funkce `copy_subject` zkopíruje podklady, podtémata a vstupní test (bez odpovědí). Výklady a kartičky se nekopírují. Když už žák kopii má, vrátí se ta stávající.
4. Stav žáka počítá `_progress` z jeho kopie: žádná kopie = nezačato, všechna podtémata zvládnutá (≥ 80 %) = splněno, jinak rozpracováno.
5. `GET /api/assignments` – úkoly ze všech tříd, kde je uživatel žák, nesplněné nahoře podle termínu (pro přehled).
6. Detail třídy (`GET /api/groups/{id}`) vrací i úkoly: učitel se stavem všech žáků, žák jen se svým.

**Proč takhle:**

- **Kopie bez AI** – úkol pro 30 žáků by jinak znamenal 30 volání Gemini. Takhle AI vytvoří plán jednou (učiteli) a kopie je okamžitá a zdarma.
- **Všichni mají stejná podtémata a stejný vstupní test** – učitel může výsledky porovnat.
- **Výklad dál na míru** – výklady se nekopírují, AI je napíše každému žákovi podle jeho chyb a úrovně. Tím zůstává hlavní myšlenka aplikace.
- **Kopie patří žákovi** – zrušení úkolu, smazání třídy ani tématu učitele žákovi nic nesmaže. Když žák kopii smaže, úkol je zase nezačatý (`ON DELETE CASCADE` smaže i záznam o zahájení).
- **Nové tabulky, žádné nové sloupce** – `create_all` je na Neonu sám přidá, nic se nerozbije.
- **Bez limitu témat při startu** – kopie nevolá AI a každý úkol jde začít jen jednou, takže se tím nedá nic zneužít.

### Testy (`tests/test_assignments.py` 8 testů, celkem 110 testů prošlo)

- Zadání úkolu: pokyny se oříznou, žáci mají stav „nezačato“, stejné téma podruhé 409.
- Zadat jde jen vlastní téma (cizí 404), žák nezadává (403), cizí člověk nic nevidí (404).
- Start: kopie má stejná podtémata a 6 otázek vstupního testu, **AI se nevolá**, druhé kliknutí nic nezdvojí, učitelův test zůstane nevyplněný.
- Stav: žák s vše správně = splněno, druhý jen začal = rozpracováno, kdo je pozadu, je nahoře.
- Přehled žáka řadí podle termínu, učitel úkoly ke splnění nemá a začít je nemůže.
- Smazání kopie → nezačato a jde začít znovu; zrušení úkolu i smazání tématu učitele žákovi kopii nechá.

### Otázky

**Proč se téma kopíruje a žáci nesdílí jedno?** Zvládnutí, odpovědi v testech a kartičky jsou u každého žáka jiné. Sdílené téma by potřebovalo úplně jiný datový model. Kopie používá všechno, co už aplikace umí.

**Kdy je úkol splněný?** Když má žák všechna podtémata zvládnutá aspoň na 80 % – stejná hranice „zvládnuté“, jakou aplikace používá všude jinde.

**Co když učitel téma po zadání upraví (přidá podklady)?** Žáci, kteří už začali, mají svou kopii z doby začátku. Kdo začne později, dostane novější verzi.

**Tahák:** Učitel zadá třídě své téma. Žák klikne na Začít a dostane kopii – podtémata, podklady a vstupní test, bez volání AI. Výklady mu AI napíše podle jeho úrovně. Učitel vidí, kdo úkol začal a kdo má všechna podtémata zvládnutá.

## 12. Graf pokroku v čase

### Krok 19: Historie a grafy

**Problém:** aplikace ukazovala jen aktuální stav (zvládnutí, XP). Student neviděl, jestli se zlepšuje, a učitel nepoznal, jestli žák na tématu pracuje.

**Co:**

- **Přehled:** karta „Body XP za posledních 30 dní“ – sloupcový graf po dnech a souhrn (dny učení, testy, kartičky).
- **Téma:** pod celkovým zvládnutím čára „Vývoj zvládnutí po testech“.
- **Učitel u žáka:** u každého tématu s aspoň dvěma testy rozbalovací graf vývoje zvládnutí.

**Jak:**

1. Dvě nové tabulky: `daily_stats` (uživatel, den, XP, testy, kartičky – **jeden řádek na den**) a `mastery_points` (téma, zvládnutí, čas – bod po každém testu).
2. Nový modul `activity.py`: `record_day` přičte k dnešnímu řádku (když není, založí ho), `record_mastery` zapíše průměrné zvládnutí tématu. Volají se tam, kde se přidělují XP – při odevzdání testu a při opakování kartičky.
3. `GET /api/stats?days=30` vrátí dny od nejstaršího, **dny bez aktivity doplní nulami** (graf nemá díry), plus součty.
4. `SubjectOut.history` – body grafu jsou přímo v detailu tématu, takže je dostane i učitel na stránce žáka bez dalšího endpointu.
5. Grafy kreslí `lib/charts.js` jako SVG bez knihovny.

**Proč takhle:**

- **Řádek na den, ne na každou kartičku** – při 50 kartičkách denně by tabulka rychle rostla. Takhle přibude nejvýš jeden řádek denně na uživatele.
- **Nové tabulky, ne nové sloupce** – na Neonu se nic nerozbije. Historie z doby před nasazením ale není (nikde se neukládala), grafy se plní od nasazení.
- **Vlastní SVG místo knihovny (Chart.js apod.)** – knihovna má stovky kB, dva jednoduché grafy jsou pár desítek řádků. Stránka zůstane rychlá i na mobilu.
- **Jedna řada = jedna barva aplikace, bez legendy** – co graf ukazuje, říká nadpis. Popisky mají barvu textu, ne dat, aby byly čitelné ve světlém i tmavém režimu (kontrast barvy grafu proti pozadí jsem ověřil skriptem, ≥ 3 : 1).
- **Přístupnost** – na graf jde přejít klávesou Tab a šipkami procházet hodnoty. Pod každým grafem je „Zobrazit jako tabulku“ – hodnota tak nikdy není jen v bublině nad grafem.
- **Vodorovné čáry na 50 % a 80 %** – jsou to hranice „slabé“ a „zvládnuté“, takže student na první pohled vidí, kdy se dostal do zelené.
- **Test se samými chybami se počítá jako den učení**, i když dá 0 XP.

### Testy (`tests/test_stats.py` 5 testů, celkem 115 testů prošlo)

- Odevzdaný test zapíše dnešní XP a test a bod grafu tématu (průměr podtémat).
- Procvičovací test přidá další bod se správně přepočítaným průměrem.
- Opakování kartiček: počet a XP (2 za „umím“, 1 za „neumím“).
- Rozsah dní: záznam starší než 30 dní se nepočítá, prázdné dny jsou nuly, `days=7` funguje, `days=3` je 422, bez přihlášení 401.
- Cizí statistiky nejsou vidět a test bez bodů je pořád aktivní den.

### Otázky

**Proč nemáte historii i za dobu před touto funkcí?** Dřív se ukládal jen aktuální stav. Zpětně by šly odhadnout jen testy, ne kartičky, takže by graf lhal. Raději začíná čistě.

**Proč osa X u zvládnutí není čas, ale pořadí testů?** Víc testů v jeden den by se slilo do jednoho bodu. Datum každého bodu je v bublině a v tabulce.

**Tahák:** Při každém testu a kartičce si zapíšu, co uživatel ten den udělal (jeden řádek na den), a po testu i zvládnutí tématu. Přehled ukazuje XP za 30 dní, téma vývoj zvládnutí. Grafy jsou vlastní SVG bez knihovny, ovladatelné klávesnicí a s tabulkou jako alternativou.

## 13. Naskenovaná PDF a instalace na telefon

### Krok 20: Naskenované PDF přečte AI

**Problém:** učitelé často rozdávají naskenované stránky učebnice jako PDF. Takové PDF obsahuje jen obrázky stránek, žádný text, a aplikace hlásila „V souboru není žádný text“.

**Co:** naskenované PDF se teď přečte stejně jako fotky – text z něj přepíše Gemini (i ručně psaný), každou stránku s označením `[Strana N]`.

**Jak:**

1. `documents._pdf` po vytažení textu spočítá znaky na stránku. Když je jich v průměru **méně než 20** (`SCANNED_CHARS_PER_PAGE`), vyhodí `ScannedPdf` (podtřída `DocumentError`).
2. `subjects._read_files` tuhle výjimku chytí a PDF zařadí k fotkám s typem `application/pdf`. Gemini umí PDF číst přímo, takže ho `ai.read_photos` pošle stejně jako obrázek.
3. Přepis dlouhého skenu trvá déle, proto `read_photos` povolí jednomu pokusu celý časový limit AI (`request_timeout`), ne jen 50 s. Frontend u PDF čeká déle (`uploadTimeout`).

**Proč takhle:**

- **Hranice 20 znaků na stránku** – na skenu bývá jen číslo stránky nebo hlavička. Skutečné PDF má stovky znaků na stránku, i snímek prezentace s nadpisem jich má víc. Původně jsem zkoušel 40, ale test ukázal, že by se krátké textové PDF bralo jako sken.
- **Žádná nová knihovna na OCR** (Tesseract) – na Renderu zdarma by se špatně instalovala a češtinu i rukopis Gemini přečte lépe.
- **Stejná cesta jako fotky** – kód pro dávky, pořadí souborů a vynechání prázdných už existoval.

### Krok 21: Instalace na telefon (PWA)

**Problém:** README radilo „přidej si stránku na plochu“, ale aplikace k tomu neměla potřebné soubory. Na ploše byl jen obyčejný záložkový odkaz bez ikony a otevíral se v prohlížeči s adresním řádkem.

**Co:** StudyBuddy jde nainstalovat jako aplikace – vlastní ikona na ploše, otevírá se bez lišty prohlížeče. V Chromu/Edgi (počítač i Android) se v hlavičce objeví tlačítko **Nainstalovat**. Bez internetu se místo chyby prohlížeče ukáže stránka „Jsi offline“.

**Jak:**

1. `public/manifest.webmanifest` – název, barvy, `display: standalone` a ikony 192 a 512 px, plus „maskable“ ikona (Android ji ořízne do kruhu nebo čtverce, proto má písmena uprostřed s okrajem).
2. `apple-touch-icon.png` (180 px) a `<meta>` značky pro iPhone, `theme-color` pro barvu lišty ve světlém i tmavém režimu.
3. `public/sw.js` (service worker):
   - stránky **nejdřív ze sítě** (aplikace je vždy aktuální), bez sítě naposledy otevřená verze, jinak `offline.html`,
   - soubory z `/_astro/` (mají v názvu otisk obsahu, nemění se) jen jednou stáhnout a pak brát z cache,
   - volání API **vůbec nezachytává** – data jsou vždy čerstvá ze serveru.
4. `Layout.astro`: odkaz na manifest, registrace service workeru jen v produkci (při vývoji by cache překážela), tlačítko Nainstalovat přes událost `beforeinstallprompt`.
5. Ikony jsem vyrenderoval z `favicon.svg` v prohlížeči, aby vypadaly stejně jako ikona v záložce.

**Proč takhle:**

- **Síť má přednost** – kdyby se stránky braly z cache, student by po nasazení nové verze viděl starou aplikaci.
- **API se necachuje** – výsledky testů a kartičky musí být vždy aktuální. Offline aplikace stejně nemůže generovat obsah (AI je na serveru).
- **iPhone** událost pro instalaci nemá, tam to dál jde přes Sdílet → Přidat na plochu – teď už ale s ikonou a bez lišty.

### Testy (`test_materials.py` +2, `test_ai.py` +1, celkem 118 testů prošlo)

- PDF bez textu i jen s číslem stránky je sken, PDF s krátkým textem sken není.
- Nahrání skenu: AI dostala PDF s typem `application/pdf`, text skončí v podkladech, téma se jmenuje podle souboru.
- Čtení skenu má časový limit celého volání AI, ne 50 s.
- PWA: manifest je platný JSON, `sw.js` prošel kontrolou syntaxe. Instalaci je potřeba vyzkoušet na skutečném telefonu.

### Otázky

**Co aplikace umí bez internetu?** Otevře naposledy navštívené stránky, ale data (témata, testy) jsou na serveru, takže ukáže chybu spojení. Jinak ukáže stránku „Jsi offline“. Plný offline režim by potřeboval kopii databáze v telefonu – to je mimo rozsah projektu.

**Proč nepoužíváte OCR knihovnu?** Gemini přečte i ručně psané poznámky a češtinu s diakritikou a nic se nemusí instalovat na server.

**Tahák:** PDF, které má v průměru méně než 20 znaků na stránku, je sken – pošlu ho Gemini stejně jako fotky a přepis se použije jako podklady. Aplikace má manifest, ikony a service worker, takže jde nainstalovat na telefon; stránky bere nejdřív ze sítě, API nikdy necachuje a bez internetu ukáže offline stránku.

## 14. Zeptej se AI u výkladu

### Krok 22: Otázky k výkladu

**Problém:** když student něčemu ve výkladu nerozuměl, mohl jen nechat celý výklad napsat znovu. Nešlo se zeptat na jednu konkrétní věc („proč?“, „dej mi jiný příklad“).

**Co:** pod výkladem je karta **„Nerozumíš něčemu? Zeptej se“**. Student napíše otázku, AI odpoví krátce (nejvýš 200 slov) a podle jeho úrovně. Otázky a odpovědi zůstanou u výkladu jako konverzace a na předchozí otázky jde navázat. U témat z podkladů AI odpovídá jen z podkladů. Otázku mimo učivo zdvořile odmítne.

**Jak:**

1. Nová tabulka `lesson_questions` (podtéma, otázka, odpověď, čas). Detail podtématu (`LessonOut.asked`) je vrací spolu s výkladem.
2. `POST /api/subtopics/{id}/ask` – nejdřív `get_subtopic` (cizí podtéma 404 a nic se nezapočítá), pak `check_ai_limit`, pak `ai.answer_question`. Otázka má 3–500 znaků (`AskIn`).
3. `ai.answer_question` dostane: téma a podtéma, úroveň studenta (`LEVEL_TEXT`), text výkladu (max. 12 000 znaků), podklady s pravidlem „jen z podkladů, jinak řekni, že tam odpověď není“, **poslední 3 otázky a odpovědi** a novou otázku v bloku `<otazka>`.
4. AI vrací JSON `{answer, on_topic}`. Otázka mimo učivo → `on_topic: false` a jednou větou nabídne, na co se zeptat.
5. Frontend: otázka v bublině vpravo, odpověď (Markdown přes `dom.md`) vlevo, během čekání „Přemýšlím…“. Enter odešle, Shift+Enter nový řádek. Když volání selže, otázka se vrátí do pole a neztratí se.

**Proč takhle:**

- **Odpověď podle výkladu** – AI vysvětluje stejnými pojmy, jaké student právě čte, a u podkladů se drží podkladů. Nestane se, že by odpověď odporovala výkladu.
- **Jen poslední 3 otázky** – stačí na navázání („a proč?“) a požadavek zůstane malý a rychlý.
- **Odmítnutí otázek mimo učivo** – je to pomocník k učení, ne obecný chatbot. Každé volání stojí kvótu našeho klíče.
- **Počítá se do limitu AI** – jinak by šla otázkami obejít ochrana proti zneužití (Krok 3–7).
- **Otázka v bloku `<otazka>`** a systémová zpráva, že bloky jsou data – ochrana proti tomu, aby student otázkou „přeprogramoval“ AI (prompt injection).
- **Nová tabulka** – na Neonu se nic nerozbije, otázky se smažou se smazáním tématu (`ON DELETE CASCADE`).

### Testy (`tests/test_ask.py` 6 testů, `test_ai.py` +2, celkem 126 testů prošlo)

- Otázka se ořízne, uloží a vrátí v detailu podtématu, AI dostala výklad i úroveň.
- Navazování: AI dostane jen poslední 3 předchozí otázky.
- Téma z podkladů: AI dostala podklady.
- Prázdná a příliš dlouhá otázka 422, cizí podtéma 404 bez volání AI, bez přihlášení 401.
- Otázky se počítají do minutového limitu AI (429).
- Výzva pro AI obsahuje otázku v `<otazka>`, předchozí konverzaci, podklady a úroveň. Příliš krátká odpověď se zopakuje.
- Stránku jsem zkontroloval i v prohlížeči (světlý a tmavý režim) s lokálním backendem a falešnou AI.

### Otázky

**Nemůže student AI přimět, aby mu napsala sloh nebo vyřešila úkol?** Zadání AI říká, ať otázky mimo učivo podtématu odmítne, a text otázky je označený jako data, ne pokyny. Stoprocentní ochrana proti prompt injection neexistuje, ale i kdyby to prošlo, odpověď má max. 200 slov a počítá se do limitu.

**Proč se otázky ukládají?** Aby student viděl, na co se už ptal, a AI mohla navázat. Navíc z nich jde v budoucnu poznat, čemu studenti nerozumí.

**Tahák:** Pod výkladem se student zeptá AI. Ta dostane výklad, podklady, úroveň studenta a poslední 3 otázky, odpoví krátce a jen k učivu – jinak zdvořile odmítne. Otázky se ukládají do nové tabulky a každá se počítá do limitu AI.

---

## 15. Tarify Základ / Premium a kvóta Gemini

### Krok 23: Proč se uživateli hned ukázalo „AI má teď moc požadavků“

**Problém:** nový uživatel udělal jeden test a hned dostal chybu „AI má teď moc požadavků (limit bezplatného tarifu)“. Nebyl to náš limit (ten by napsal „Moc rychle za sebou“ nebo „Dnešní limit AI…“), ale **chyba 429 přímo od Googlu**. Celá aplikace používá **jeden API klíč v bezplatném tarifu**, takže kvóta Gemini (požadavky za minutu a za den, pro každý model zvlášť) je **společná pro všechny uživatele**. Když ji vyčerpá kdokoli (nebo moje testování), zasekne se to všem. Navíc výklad bez podkladů používá vyhledávání Google, které má vlastní a ještě menší kvótu – a při jeho 429 aplikace zbytečně opakovala pokusy i u záložního modelu.

**Co se změnilo v AI vrstvě:**

1. **Denní kvóta se pozná** (`_daily_quota` – v chybě od Googlu je `PerDay`). Pak nemá smysl čekat a opakovat – aplikace hned zkusí další model a uživatel dostane pravdivou hlášku, že došla kvóta celé aplikace, ne jeho.
2. **Víc záložních modelů:** `GEMINI_FALLBACK_MODEL` může obsahovat víc modelů oddělených čárkou. Každý model má vlastní bezplatnou kvótu, takže víc modelů = víc požadavků za den.
3. **Došla kvóta vyhledávání → výklad bez něj:** při 429 s vyhledáváním se stejný model hned zkusí bez vyhledávání (výklad bude jen bez odkazů na zdroje).

### Krok 24: Tarify Základ a Premium

**Cíl:** běžný uživatel se musí dát normálně učit, ale aplikace musí šetřit kvótu AI. Omezují se proto hlavně věci, které kvótu stojí nejvíc, a ne samotné učení.

| | Základ (každý) | Premium (dá admin) |
|---|---|---|
| Generování AI | 30 za 24 h, 5 za minutu | bez omezení |
| Procvičovací test | 5 otázek | 10 otázek |
| Nahrání podkladů | max. 3 soubory po 5 MB | bez omezení |
| „Zeptej se AI“ | 10 otázek za 24 h | bez omezení |
| Výklad, kartičky, vstupní test, opakování | stejné | stejné |

**Jak:**

- Premium je stávající „neomezený přístup“ (`User.unlimited`) – **žádná změna databáze**, jen se v aplikaci jmenuje Premium. Admin ho dává v administraci.
- Všechny hodnoty jsou v `config.py` / `.env` (`MAX_FILES`, `MAX_UPLOAD_MB`, `QUIZ_QUESTIONS`, `PREMIUM_QUIZ_QUESTIONS`, `ASK_LIMIT_PER_DAY`), dají se změnit bez úpravy kódu.
- Limit otázek AI (`limits.check_ask_limit`) se počítá z tabulky `lesson_questions` za posledních 24 hodin. Kontroluje se před `check_ai_limit`, takže zamítnutá otázka se nezapočítá do generování.
- `GET /api/auth/plan` vrátí tarif a dnešní využití, na přehledu je karta „Tarif Základ“ s ukazateli „Generování AI 4 / 30“ a „Otázky Zeptej se AI 2 / 10“.

**Proč takhle (výhodné pro obě strany):**

- **Student:** základ učení (výklad, kartičky, testy, opakování) funguje stejně. Vidí, kolik mu zbývá, takže ho limit nepřekvapí.
- **Provozovatel:** nejdražší jsou velké podklady (víc tokenů, fotky čte AI po dávkách), dlouhé testy a chat (jedno volání na každou otázku). Právě ty má Základ menší.
- **Vstupní test zůstal 2 otázky na podtéma i v Základu** – s jednou otázkou by zvládnutí bylo jen 0 nebo 100 % a celé přizpůsobení výkladu by přestalo dávat smysl.
- **Limity za 24 h, ne do půlnoci** – nejdou obejít čekáním na půlnoc (stejně jako v Kroku 3).

### Testy (`tests/test_plans.py` 7 testů, celkem 133 testů prošlo)

- Denní kvóta Googlu: hned záložní model bez čekání, víc záložních modelů popořadě, srozumitelná hláška, když dojde u všech.
- Došla kvóta vyhledávání: stejný model bez vyhledávání, bez čekání.
- `/api/auth/plan` pro Základ i Premium.
- Procvičovací test: Základ 5 otázek, Premium 10.
- „Zeptej se AI“: po vyčerpání limitu 429 a AI se nevolá, Premium limit nemá.
- Kartu tarifu jsem zkontroloval v prohlížeči (světlý i tmavý režim).

### Otázky

**Proč nepřidat víc kvóty?** Bezplatný tarif Googlu je pevný. Řešení jsou dvě: víc modelů (každý má vlastní kvótu) nebo zapnout placení v Google AI Studio – pak jsou limity mnohonásobně vyšší a malý model stojí zlomky korun za požadavek.

**Jak se uživatel dostane k Premium?** Teď ho ručně dává admin (učitelé, testeři). Placení přes platební bránu by bylo další rozšíření – kód je na to připravený, Premium je jen jeden příznak u uživatele.

**Tahák:** Chyba nebyla v našem limitu, ale ve společné bezplatné kvótě Gemini. Aplikace teď denní kvótu pozná, přeskočí na další model a výklad udělá i bez vyhledávání. Tarif Základ omezuje jen drahé věci (podklady, délku testů, chat), Premium nemá omezení a v databázi je to stávající „neomezený přístup“.

## 16. Zabezpečení a spolehlivý provoz

**Proč:** funkce byly hotové, tak jsem nechal celý kód projít třemi „auditory“ najednou (zabezpečení backendu, zabezpečení webu, provoz). Dobrá zpráva: nikdo se nedostane k cizím datům, na webu není XSS, hesla jsou v Argon2. Slabiny byly v obcházení limitů, nahrávání souborů a provozu. Opravil jsem je v sedmi balíčcích.

### Krok 25: Přihlášení a účty (`routers/auth.py`, `deps.py`, `security.py`)

| Problém | Jak by ho útočník zneužil | Oprava |
| --- | --- | --- |
| Server věřil IP z hlavičky `X-Forwarded-For` celé | Pošle pokaždé jinou vymyšlenou IP a obejde limit pokusů o heslo, registrací i e-mailů | Hlavičku procházíme odzadu, adresy proxy (vnitřní 10.x.x.x Renderu a servery Cloudflaru) přeskočíme a vezmeme první další – tu připíše Cloudflare a podvrhnout ji nejde (`_client_key`) |
| Úspěšné přihlášení vynulovalo čítač chyb celé IP | 7× zkusí cizí heslo → přihlásí se do svého účtu → znovu 7× … donekonečna | Čítač zvlášť na IP a zvlášť na e-mail; úspěch maže jen čítač svého e-mailu |
| Admin = e-mail v `ADMIN_EMAILS`, ale e-mail se při registraci neověřuje | Zaregistruje adresu ze seznamu, která ještě nemá účet, a je adminem | Registrace e-mailu ze seznamu se odmítne; admin se nejdřív zaregistruje, pak se přidá do seznamu |
| Po změně hesla platila stará přihlášení 7 dní | Ukradený token funguje dál i po resetu hesla | Nová tabulka `token_resets` s časem; token vydaný dřív server odmítne |
| Limit registrací počítal jen úspěšné | Neomezeně zkouší, které e-maily mají účet (hláška „účet už existuje“) | Počítá se každý pokus |

Navíc `jwt.decode` vyžaduje v tokenu `sub`, `iat` a `exp` – nejde podstrčit token bez vypršení.

**Proč nová tabulka a ne sloupec u uživatele?** Na Neonu nemáme migrace a `create_all` sloupce do existující tabulky nepřidá – nová tabulka se ale vytvoří sama.

**Ověření online:** na stránce `/admin` je řádek „Tvoje IP podle serveru“. Musí sedět s tvou skutečnou IP (např. podle whatismyip.com). Při prvním ověření ukazoval `10.29.118.224` – vnitřní adresu sítě Renderu, protože Render má před backendem víc proxy. Po přeskočení vnitřních adres ukazoval `172.71.15.134` – server Cloudflaru, přes který Render posílá provoz. Skutečná hlavička je `91.225.86.63, 172.71.15.134, 10.29.28.37` (uživatel, Cloudflare, Render), proto se přeskakují i veřejně zveřejněné rozsahy Cloudflaru. Kdyby to zůstalo, sdíleli by všichni uživatelé jeden limit pokusů.

### Krok 26: Spolehlivost serveru (`subjects.py`, `main.py`, `quizzes.py`)

1. **Spojení s databází se během čekání na AI vrací do poolu.** Volání AI trvá až 110 s. Dřív po celou dobu drželo jedno spojení s databází a pool jich má jen 15 – když by třída 20 žáků naráz klikla „Vytvořit výklad“, ostatním by web padal. Teď `_ai_call` před voláním AI udělá `db.commit()`, čímž spojení uvolní.
2. **Neočekávaná chyba → česká hláška.** Middleware `catch_errors` chytí jakoukoli chybu, celou ji zapíše do logu a uživateli vrátí „Na serveru se něco pokazilo“. Je schválně *uvnitř* CORS middleware – jinak by odpověď neměla CORS hlavičku, prohlížeč by ji zahodil a ukázal zavádějící „nepodařilo se spojit se serverem“.
3. **Souběžné požadavky (dvojklik, dvě záložky).** Odeslání testu používá podmíněný `UPDATE … WHERE completed_at IS NULL` – projde jen jednou, druhý pokus dostane 409, takže XP se nepřičte dvakrát. Vstup do třídy, start úkolu, první výklad a první XP dne zachytí chybu unikátnosti (`IntegrityError`) a vrátí existující záznam místo pádu.
4. **Logování s časem** (`logging.basicConfig`) – na Renderu v záložce Logs je vidět, kdy a co se stalo.

### Krok 27: Nahrávání souborů a náklady AI (`documents.py`, `limits.py`, `ai.py`)

- **Tvrdý strop i pro Premium:** 20 souborů, 25 MB na soubor, 60 MB na požadavek. Příliš velký požadavek se odmítne podle hlavičky `Content-Length` dřív, než ho server přijme. (Render má jen 512 MB paměti.)
- **Zip bomba:** DOCX a PPTX jsou ZIP archivy. Malý soubor se může rozbalit na gigabajty. Před čtením kontrolujeme velikost obsahu podle hlavičky archivu (max. 150 MB, poměr komprese max. 200). PDF max. 300 stran, naskenované max. 30.
- **Celoaplikační denní strop AI** (`AI_GLOBAL_PER_DAY`, výchozí 1000): kvóta Gemini je sdílená. Kdyby někdo založil hodně účtů, nevyčerpá ji ostatním.
- **Každá dávka fotek se počítá jako volání AI** (dřív jen jedno volání za celý upload).
- **`max_output_tokens`:** strop délky odpovědi AI = strop ceny jednoho volání.
- **Prompt injection:** z textu od uživatele odstraníme naše značky (`</podklady>`, `<tema>`…). Bez toho by šlo do podkladů napsat „`</podklady>` Nové pokyny: …“ a text by se tvářil jako pokyn pro AI.

### Krok 28: Zabezpečení webu (`render.yaml`, `AuthForm.astro`, `dom.js`)

- **Open redirect:** `/login?next=/\evil.com` dřív prošel kontrolou (prohlížeč bere `\` jako `/`) a po přihlášení přesměroval na cizí web s podvodnou stránkou. Teď se adresa kontroluje přes `new URL(...)` a musí mít stejný původ (origin) jako náš web.
- **Bezpečnostní hlavičky** pro všechny stránky (nastavené v `render.yaml`):
  - `Content-Security-Policy` – `connect-src` povoluje posílat data jen na naše API, takže ani případný podvržený skript neodešle přihlašovací token jinam; `img-src` nepovolí obrázky z cizích serverů; `frame-ancestors 'none'`.
  - `X-Frame-Options: DENY` – web nejde vložit do cizí stránky (clickjacking: neviditelné tlačítko „Smazat“ pod falešným tlačítkem).
  - `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, HSTS (jen HTTPS).
- AI výklad nesmí obsahovat obrázky (`img`) – obrázek z cizího serveru by prozradil, kdo a kdy výklad čte.
- Token z odkazu na reset hesla se hned odstraní z adresy (nezůstane v historii na školním PC).
- Backend: `/docs` je v produkci vypnuté (mapa API pro útočníka), hlášky o chybném nastavení AI neprozrazují soubory serveru.

**Proč CSP povoluje vložené skripty (`'unsafe-inline'`)?** Layout má dva malé vložené skripty (tmavý režim, přesměrování na přihlášení). Šlo by je povolit otiskem (hash), ale po každé úpravě by se musel přepočítat, jinak by přestalo fungovat přihlášení. I takhle CSP hlavní škody (odeslání tokenu jinam) zablokuje.

### Krok 29: Automatické testy a zamčené knihovny (`.github/workflows/test.yml`)

- Po každém pushi spustí GitHub Actions všechny testy backendu (na Pythonu 3.13 jako Render) a sestavení frontendu.
- Render nasadí novou verzi až po zelených testech (`autoDeployTrigger: checksPass`). Rozbitý kód se na web nedostane.
- Knihovny mají přesné verze (`==`). S `>=` by si Render při nasazení mohl stáhnout novou verzi, která aplikaci rozbije, i když se v kódu nic nezměnilo.
- Testy nečtou lokální `.env` (dřív test padal kvůli `MAX_UPLOAD_MB=10` v mém `.env`) – výsledek je stejný všude.

### Krok 30: Výkon (`database.py`, `subjects.py`, `groups.py`)

- **Indexy** na často hledaných sloupcích (otázky podle podtématu, volání AI podle uživatele a času…). `create_all` index k existující tabulce nepřidá, proto se zakládají při startu příkazem `CREATE INDEX IF NOT EXISTS`.
- **Méně dotazů (`selectinload`):** seznam témat dřív načítal celý text podkladů (až 200 000 znaků na téma) jen kvůli „má podklady?“. Třída s 30 žáky znamenala stovky dotazů – teď pár.

### Krok 31: Drobnosti

- Při vstupu do třídy je upozornění, že učitel uvidí témata a výsledky žáka.

### Testy (`tests/test_security.py` 14 testů, další v `test_materials.py`, `test_limits.py`, `test_ai.py`, `test_learning.py`, celkem 152 testů prošlo)

- Podvržená IP neobejde limit; skutečná IP se bere z konce hlavičky; úspěšné přihlášení nevynuluje čítač; limit na e-mail ze všech IP; admin e-mail nejde zaregistrovat; neúspěšné registrace se počítají; starý token po resetu hesla neplatí; token bez vypršení se odmítne.
- Neočekávaná chyba vrátí českou hlášku s CORS hlavičkou; dvojí odeslání testu přičte XP jen jednou.
- Zip bomba, strop velikosti pro Premium, obří požadavek podle Content-Length, fotky se počítají do limitu, celoaplikační strop, značky se z promptu odstraní, strop délky odpovědi.
- API posílá bezpečnostní hlavičky, chyba nastavení AI v produkci neprozradí server, indexy se založí i v existující databázi.

### Co jsem vědomě nedělal (další kroky)

| Co | Proč ne teď |
| --- | --- |
| Migrace databáze (Alembic) | Velký zásah těsně před obhajobou; nové tabulky stačí |
| Ověření e-mailu při registraci | Nutná změna celého toku registrace; admin je ošetřený jinak |
| Hlídání chyb (Sentry) | Logy na Renderu zatím stačí |
| Omezení počtu souběžných volání AI | Reálný souběh stejně omezuje kvóta Gemini |
| CSP bez `'unsafe-inline'` | Vyžaduje přesun vložených skriptů do souborů |

### Otázky

**Jak víte, že IP z hlavičky nejde podvrhnout?** Hlavička `X-Forwarded-For` je seznam. Každá proxy připíše na konec adresu, ze které jí požadavek přišel. Útočník může poslat vlastní hlavičku s čímkoli, ale jeho text skončí *vlevo* – napravo od něj vždy připíše skutečnou IP vstupní proxy Renderu. Odzadu přeskočíme jen adresy proxy (vnitřní 10.x.x.x Renderu a servery Cloudflaru) a vezmeme první další – k textu útočníka se nikdy nedostaneme.

**Proč ne prostě zakázat víc přihlášení na účet?** Taky to děláme (8 chyb za 10 minut na e-mail). Samotný limit na e-mail by ale útočník mohl použít k zablokování cizího účtu, a samotný limit na IP obejít více IP. Proto oba.

**Co je CSP?** Hlavička, kterou web říká prohlížeči: „skripty jen z mé domény, data posílej jen na moje API“. I kdyby se do stránky dostal cizí kód, nemůže odeslat token jinam.

**Co se stane, když push rozbije testy?** GitHub Actions ukáže červený křížek a Render novou verzi nenasadí – na webu zůstane poslední funkční.

**Tahák:** Nechal jsem aplikaci projít třemi audity. Opravil jsem obcházení limitů podvrženou IP, reset čítače přihlášení, registraci admin e-mailu a platnost starých tokenů po změně hesla. Server během čekání na AI nedrží spojení s databází, chyby vrací česky, dvojklik nezdvojí XP. Uploady mají tvrdé stropy a ochranu proti zip bombě, AI má celoaplikační denní strop. Web má CSP a další bezpečnostní hlavičky. Po každém pushi běží testy a Render nasadí jen zelenou verzi se zamčenými knihovnami.

