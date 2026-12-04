# BTTS DUBLE — Cloudflare Free backend

Prywatny backend dla małej grupy użytkowników. Wykorzystuje Cloudflare Workers + D1. Nie używa Supabase ani płatnego API sportowego. Worker nie stawia zakładów i nie wysyła powiadomień push.

## Wdrożenie z telefonu — bez terminala

1. Otwórz https://dash.cloudflare.com/ i utwórz konto. Pozostań na planie **Free**. Nie wybieraj Workers Paid ani płatnego planu D1.
2. W panelu wybierz **Workers & Pages → Create → Create Worker**. Nazwij go `btts-duble-api`, utwórz i otwórz edytor kodu.
3. W repozytorium otwórz plik `cloudflare/src/index.ts`, skopiuj całą zawartość i wklej do edytora Workera, a następnie zapisz i wdroż.
4. W Cloudflare przejdź do **Storage & databases → D1 SQL Database → Create database**. Nazwij bazę `btts-duble`.
5. Otwórz nową bazę, przejdź do konsoli SQL i wykonaj całą zawartość pliku `cloudflare/migrations/0001_init.sql`.
6. Wróć do Workera → **Settings → Bindings → Add → D1 database**. Ustaw nazwę zmiennej (binding) dokładnie `DB` i wybierz bazę `btts-duble`. Zapisz i ponownie wdroż Workera.
7. W Workerze otwórz **Settings → Variables and Secrets** i dodaj jako sekrety (nie jako zwykłe tekstowe zmienne):
   - `ADMIN_EMAIL` — Twój adres e-mail administratora;
   - `ADMIN_PASSWORD` — mocne, unikalne hasło administratora;
   - `SESSION_SECRET` — długi losowy sekret, minimum 32 losowe znaki;
   - `FEED_PUBLISH_TOKEN` — inny, osobny długi losowy sekret.
8. Zapisz i wdroż Workera ponownie. Jego adres będzie wyglądał podobnie do `https://btts-duble-api.<twoja-nazwa>.workers.dev`. Otwórz ten adres z końcówką `/health`; powinien zwrócić `{"ok":true,...}`.
9. W GitHub → repozytorium → **Settings → Secrets and variables → Actions** dodaj:
   - Repository variable `CLOUDFLARE_API_URL` — adres Workera bez końcowego ukośnika;
   - Repository secret `CLOUDFLARE_FEED_PUBLISH_TOKEN` — dokładnie tę samą wartość co Workerowy `FEED_PUBLISH_TOKEN`.
10. Po ustawieniu tych danych uruchom workflow **Build BTTS DUBLE Android APK** ponownie. Workflow bota opublikuje feed do Workera po zakończeniu udanego skanu.

## Konfiguracja przez Wrangler (alternatywa)

Plik `wrangler.toml` zawiera szablon konfiguracji. Przy wdrożeniu z komputera utwórz D1, wstaw jego identyfikator w `database_id`, wykonaj migrację i ustaw te same cztery sekrety poleceniami Wrangler. Nie ma potrzeby korzystania z płatnych funkcji.

## Dostęp

- Administrator loguje się przez `ADMIN_EMAIL` i `ADMIN_PASSWORD`.
- W aplikacji administrator tworzy zaproszenie dla konkretnego adresu e-mail.
- Worker zwraca jednorazowy kod ważny 7 dni. Przekaż go znajomemu prywatnie — kod nie jest wysyłany automatycznie e-mailem.
- Znajomy wybiera w aplikacji „Mam kod zaproszenia”, podaje ten sam e-mail, kod i własne hasło (minimum 10 znaków).
- Konto członka można zablokować endpointem `POST /admin/revoke` (Bearer token administratora, JSON `{"email":"adres@example.com"}`). Blokada jest sprawdzana przy każdym żądaniu API.

Hasła członków są przechowywane jako PBKDF2-SHA256 z osobnymi losowymi solami. Sesje są podpisane HMAC i ważne 7 dni. Sekret publikacji feedu i hasło administratora nigdy nie trafiają do APK.

## Limity i koszty

Używamy wyłącznie zasobów planu Free. Plan Free ma limity dzienne i magazynowe — nie jest bezlimitowy i nie daje gwarancji nieprzerwanej dostępności. Nie włączaj planu płatnego ani nie dodawaj płatnych usług.

## Co nie jest jeszcze wdrożone

- Powiadomienia push (wymaga osobnej konfiguracji Firebase).
- Automatyczne wysyłanie zaproszeń i resetów haseł e-mailem — kody przekazuje się ręcznie.
- Test end-to-end na rzeczywistym koncie Cloudflare; wymaga wdrożenia Workera i ustawienia sekretów.
