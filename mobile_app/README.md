# BTTS DUBLE — Android (Cloudflare Free)

Prywatna aplikacja Android dla małej grupy użytkowników. Pokazuje opublikowane duble BTTS FT, analizę i historię. Nie zawiera tokenu Telegrama, klucza publikacji ani hasła administratora. Nie stawia zakładów.

## Backend

Backend jest w katalogu `cloudflare/`:
- Cloudflare Worker: logowanie, rejestracja z kodem, prywatny feed, zaproszenia i blokowanie kont.
- Cloudflare D1: konta, jednorazowe zaproszenia i feed.
- Hasła członków: PBKDF2-SHA256 + indywidualna sól.
- Sesje: podpisane HMAC JWT, ważne 7 dni; blokada konta jest sprawdzana przy każdym żądaniu.
- Publikacja z GitHub Actions: osobny sekret `CLOUDFLARE_FEED_PUBLISH_TOKEN`.

Instrukcję wdrożenia i migracji znajdziesz w `cloudflare/README.md`.

## Konfiguracja GitHub

Po wdrożeniu Workera dodaj:
- Repository variable `CLOUDFLARE_API_URL` — pełny adres Worker, np. `https://btts-duble-api.<twoja-nazwa>.workers.dev`.
- Repository secret `CLOUDFLARE_FEED_PUBLISH_TOKEN` — dokładnie ten sam sekret co `FEED_PUBLISH_TOKEN` w Workerze.

Workflow BTTS używa tych danych do publikacji prywatnego feedu do D1. Jeśli zmienne nie są ustawione, publikacja feedu jest pomijana — nie publikuje awaryjnie danych publicznie.

Workflow budowania APK przekazuje sam adres API przez `--dart-define=API_BASE_URL`. Adres API nie jest sekretem. Token sesji jest przechowywany w Android Keystore przez `flutter_secure_storage`.

## Administrator i znajomi

1. Administrator loguje się adresem i hasłem zapisanymi jako sekrety Cloudflare `ADMIN_EMAIL` i `ADMIN_PASSWORD`.
2. W aplikacji wybiera ikonę zaproszenia i wpisuje e-mail znajomego.
3. Aplikacja tworzy jednorazowy kod ważny 7 dni. Administrator przekazuje go znajomemu prywatnym kanałem.
4. Znajomy wybiera „Mam kod zaproszenia”, wpisuje ten sam e-mail, kod i własne hasło (minimum 10 znaków).
5. Administrator może zablokować konto przez endpoint `POST /admin/revoke` (Bearer token administratora, JSON `{"email":"adres@example.com"}`).

**Zaproszenia nie są wysyłane e-mailem automatycznie.** Nie skonfigurowano dostawcy poczty; kod należy przekazać ręcznie. Nie udostępniaj kodu publicznie.

## Budowanie APK

GitHub Actions → **Build BTTS DUBLE Android APK** → Run workflow. Artefakt pojawi się po poprawnym zakończeniu budowania. Jeżeli `CLOUDFLARE_API_URL` nie jest jeszcze ustawiony jako Repository variable, APK pokaże ekran konfiguracji zamiast logowania.

## Ograniczenia

- Powiadomienia push nie są wdrożone.
- Brak automatycznej wysyłki e-maili z zaproszeniem i resetem hasła.
- Free plan Cloudflare ma limity; nie jest to usługa bez limitu ani gwarancja ciągłej dostępności.
- Repozytorium jest publiczne. Nie umieszczaj w nim sekretów, prywatnych kodów zaproszeń ani prywatnych danych użytkowników.
