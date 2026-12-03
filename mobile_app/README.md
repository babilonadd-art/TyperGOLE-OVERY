# BTTS DUBLE — Android (prywatna wersja)

Aplikacja Flutter dla Androida: dzisiejsze duble BTTS, analiza, historia, odświeżanie danych i otwieranie linków do kursów. Aplikacja nie umieszcza tokenu Telegrama ani klucza service-role w APK.

## Prywatność i dostęp

- Aplikacja nie pobiera typów z publicznego pliku GitHub.
- Logowanie odbywa się przez Supabase Auth (e-mail i hasło).
- Rejestracja publiczna powinna być wyłączona w ustawieniach Supabase — konta tworzy się wyłącznie przez zaproszenie.
- Tabela `mobile_feed` ma włączone RLS; zalogowani użytkownicy mogą tylko odczytywać dane. Zapis wykonuje wyłącznie workflow bota przez klucz service-role.
- Funkcja `invite-user` sprawdza JWT i porównuje e-mail zalogowanej osoby z sekretem `ADMIN_EMAIL`. Tylko administrator może wysyłać zaproszenia.
- Klucz anon/publishable w aplikacji jest identyfikatorem publicznym Supabase; bezpieczeństwo danych zapewniają RLS i brak uprawnień zapisu dla klientów. Klucz service-role nigdy nie może trafić do APK.

## Jednorazowa konfiguracja prywatnego serwera

1. Utwórz projekt w Supabase.
2. W SQL Editor wykonaj plik `supabase/migrations/202612040001_private_mobile_feed.sql`.
3. W Authentication ustaw:
   - Email provider włączony;
   - publiczne sign-up wyłączone;
   - w URL Configuration dodaj do Redirect URLs: `pl.bttsduble://login-callback/`.
4. W Supabase Edge Functions ustaw sekret `ADMIN_EMAIL` na Twój adres e-mail. Zmienne `SUPABASE_URL` i `SUPABASE_SERVICE_ROLE_KEY` są udostępniane funkcjom przez Supabase.
5. Zainstaluj Supabase CLI i wdroż funkcję:
   `supabase functions deploy invite-user`
6. W GitHub → Settings → Secrets and variables → Actions dodaj:
   - `SUPABASE_URL` — Project URL;
   - `SUPABASE_ANON_KEY` — anon/publishable key;
   - `SUPABASE_SERVICE_ROLE_KEY` — service-role key (wyłącznie sekret GitHub Actions).
7. Uruchom workflow **Build BTTS DUBLE Android APK** ponownie, aby zbudować APK z adresem prywatnego serwera.
8. Po scaleniu zmian do `main`, workflow BTTS będzie wysyłał przygotowany feed bezpośrednio do chronionej tabeli Supabase. Nie zapisuje prywatnych typów do publicznego pliku.

## Zapraszanie znajomych

Zaloguj się na konto administratora i użyj ikony „Zaproś znajomego” w aplikacji. Funkcja serwerowa wyśle zaproszenie na e-mail. Osoba zaproszona ustawia hasło z linku e-mail i loguje się w aplikacji.

## Budowanie APK

GitHub Actions → **Build BTTS DUBLE Android APK** → Run workflow. Po zakończeniu pobierz artefakt **BTTS-DUBLE-Android-APK**. Artefakt jest przechowywany przez 30 dni.

## Stan wdrożenia

Prywatny ekran logowania i bezpieczny odczyt Supabase są już dodane do kodu aplikacji. APK trzeba zbudować ponownie po ustawieniu sekretów i konfiguracji projektu Supabase.

## Co nie jest jeszcze gotowe

- Push notifications (wymaga osobnej konfiguracji Firebase).
- Test rzeczywistego logowania i zaproszeń po podłączeniu projektu Supabase.
- Końcowy test przepływu danych bota → prywatny Supabase → aplikacja po scaleniu PR.
