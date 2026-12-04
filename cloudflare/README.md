# BTTS DUBLE — Cloudflare Free: prywatny backend i migracja stanu

Backend korzysta z Cloudflare Workers + D1. Pełny dokument `data/state.json` (typy, rozliczenia, blokady duplikatów, raporty i liczniki) jest przechowywany jako jeden rekord w prywatnej bazie D1. Aplikacja mobilna otrzymuje osobny, ograniczony feed dopiero po zalogowaniu.

## Automatyczne wdrożenie z GitHuba (zalecane)

Plik `.github/workflows/deploy-btts-duble-cloudflare.yml` wdraża Workera i stosuje migracje D1 po ręcznym uruchomieniu workflow. Nie uruchamia się sam i nie wymaga planu płatnego.

Przed uruchomieniem dodaj w GitHub → **Settings → Secrets and variables → Actions**:
- Repository variable `CLOUDFLARE_ACCOUNT_ID` — Account ID konta Cloudflare.
- Repository secret `CLOUDFLARE_API_TOKEN` — token API Cloudflare.

Token utwórz w Cloudflare → **My Profile → API Tokens → Create Token → Create Custom Token**. Ogranicz go do właściwego konta i nadaj uprawnienia:
- **Account → Workers Scripts → Edit**
- **Account → D1 → Edit**

Nie wysyłaj tokena do czatu ani nie umieszczaj go w plikach repozytorium.

Następnie w GitHub → **Actions → Deploy BTTS DUBLE Cloudflare Worker → Run workflow** wybierz gałąź `app/btts-duble-android`. Workflow najpierw zastosuje migracje D1, a potem wdroży kod Workera. Po sukcesie sprawdź adres Workera z końcówką `/health` — odpowiedź powinna zawierać `"ok":true`.



1. Zaloguj się do https://dash.cloudflare.com/ i pozostań na planie **Free**. Nie włączaj planu Workers Paid ani żadnych płatnych dodatków.
2. Wejdź w **Workers & Pages → Create → Create Worker**, nazwij go `btts-duble-api`, utwórz i otwórz edytor.
3. W GitHub otwórz `cloudflare/src/index.ts`, skopiuj całą zawartość do edytora Workera i kliknij Deploy.
4. W Cloudflare otwórz **Storage & databases → D1 SQL Database → Create database**. Nazwa: `btts-duble`.
5. Otwórz bazę, przejdź do konsoli SQL i wykonaj po kolei całe pliki:
   - `cloudflare/migrations/0001_init.sql`
   - `cloudflare/migrations/0002_bot_state.sql`
   - `cloudflare/migrations/0003_chunked_bot_state.sql`
6. Wróć do Workera → **Settings → Bindings → Add → D1 database**. Nazwa zmiennej/binding: `DB`. Wybierz bazę `btts-duble`. Zapisz i ponownie Deploy.
7. W Workerze → **Settings → Variables and Secrets** dodaj jako sekrety:
   - `ADMIN_EMAIL` — adres administratora;
   - `ADMIN_PASSWORD` — mocne, unikalne hasło administratora;
   - `SESSION_SECRET` — losowy, długi sekret (co najmniej 32 znaki);
   - `FEED_PUBLISH_TOKEN` — drugi, inny losowy sekret.
8. Zapisz i ponownie Deploy. Adres Workera będzie wyglądał np. `https://btts-duble-api.<konto>.workers.dev`. Test `/health` powinien zwrócić `ok:true`.

## Podłączenie GitHub Actions

W repozytorium GitHub otwórz **Settings → Secrets and variables → Actions** i dodaj:
- Repository variable `CLOUDFLARE_API_URL` — adres Workera bez końcowego ukośnika.
- Repository secret `CLOUDFLARE_FEED_PUBLISH_TOKEN` — dokładnie ta sama wartość co Workerowy sekret `FEED_PUBLISH_TOKEN`.

## Jednorazowa migracja całego stanu

Dopiero po wdrożeniu Workera, utworzeniu obu tabel i dodaniu powyższych danych:
1. Otwórz GitHub → Actions → **Migrate BTTS state to private Cloudflare D1**.
2. Kliknij **Run workflow** na gałęzi `main`.
3. Workflow przesyła cały istniejący `data/state.json` do D1, pobiera go ponownie i sprawdza liczbę typów.
4. Dopiero po poprawnej weryfikacji usuwa `data/state.json` z bieżącego drzewa publicznego repozytorium.
5. Kolejne skany pobierają stan z D1; ważne blokady wysyłek są zapisywane do D1 przed wysłaniem wiadomości Telegram. Końcowy stan jest również synchronizowany po skanie. Gdy Cloudflare jest skonfigurowany, workflow nie zapisuje już zmian `data/state.json` do Git.

**Nie uruchamiaj migracji przed skonfigurowaniem Workera i sekretów.** Jeśli nie ma danych dostępowych, workflow zakończy się błędem i nie usunie pliku.

## Ważne ograniczenie prywatności historii Git

Usunięcie pliku z bieżącej wersji repozytorium nie usuwa automatycznie jego starszych wersji z historii publicznych commitów. Dawne kopie `data/state.json` mogą nadal być dostępne przez historię Git. Aby ukryć również stare wersje, trzeba zmienić repozytorium na prywatne albo przeprowadzić kontrolowane przepisanie historii Git (zmienia to identyfikatory commitów i wpływa na wszystkie gałęzie/klony). Tego nie wykonuję bez osobnej zgody.

## Publikacja gotowych dubli i oszczędzanie zapytań

- Bot BTTS analizuje mecze i zapisuje pełny stan; aplikacja nigdy nie uruchamia skanera ani źródeł sportowych.
- Po udanym skanie workflow uruchamia `scripts/publish_mobile_feed.py`, który grupuje wyłącznie kompletne, już wysłane duble (dokładnie dwa mecze na kupon) i publikuje mały, gotowy feed przez chroniony endpoint `/internal/publish`.
- Aplikacja zapisuje ostatni feed lokalnie na urządzeniu. Przy ponownym otwarciu pokazuje zapisane typy i nie odpytuje serwera, jeśli dane są młodsze niż 15 minut.
- Nie ma cyklicznego odpytywania w tle. Ręczne odświeżenie ma minimalny odstęp 15 minut.
- Każdy użytkownik widzi tę samą opublikowaną paczkę; liczba użytkowników nie zwiększa liczby analiz meczów ani zapytań do źródeł sportowych.

To ogranicza wywołania Workera do logowania, rejestracji, zaproszeń i rzeczywistych odświeżeń feedu. Limit 100 000 wywołań/dzień nadal obowiązuje — nie jest to gwarancja bezlimitowego działania.

## Koszty i limity

Korzystamy z planu Cloudflare Free. Ma on limity dzienne i magazynowe, więc nie jest bezlimitowy i nie daje gwarancji 100% dostępności. Nie włączaj planu płatnego. Dla małej grupy tylko czytającej typy zużycie powinno być niewielkie.

## Bezpieczeństwo

- Klucz publikacji i hasło administratora są wyłącznie sekretami Cloudflare/GitHub, nigdy w APK.
- Pełny stan bota dostępny jest tylko przez wewnętrzny endpoint z tokenem publikacji.
- Feed mobilny jest osobno chroniony logowaniem użytkownika.
- Hasła członków są haszowane PBKDF2-SHA256 z osobną solą; tokeny sesji są podpisane HMAC.
- Kody zaproszeń są jednorazowe i przekazywane ręcznie.

## Ograniczenia aplikacji

Powiadomienia push i automatyczna wysyłka e-maili nie są wdrożone. APK wymaga działającego Workera i skonfigurowanego adresu API.
