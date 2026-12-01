# TyperGOLE-OVERY

Przedmeczowy Telegram bot dla rynku **BTTS — obie drużyny strzelą gola w całym meczu (FT), TAK**.

## Źródła danych
- Terminarz, zakończone wyniki i historia drużyn: **Open Matchday** — publiczne pliki CSV, bez klucza API i bez rejestracji.
- Kursy i aktywne rynki: **Superbet**. Bot nie zgaduje kursów; wysyła typ tylko po potwierdzeniu aktywnego kursu BTTS FT.
- Dodatkowy, opcjonalny kontekst spalonych: **StatsBomb Open Data** — publiczne pliki JSON z GitHuba, bez API key, konta i płatnego planu. Bot próbuje dopasować ligę i ostatnie dostępne mecze; zapisuje liczbę spalonych obu drużyn w metrykach analizy BTTS. Zbiór StatsBomb obejmuje tylko wybrane rozgrywki i sezony, więc brak danych jest normalny. Spalone są na razie informacją pomocniczą i **nie zmieniają procentu ani decyzji o wysłaniu typu BTTS**.
- Open Matchday publikuje dane raz dziennie. Czas w plikach CSV używa stałej konwencji CET (UTC+1); bot przelicza go na czas polski.

## Strategia
- Wyłącznie spotkania, które jeszcze się nie rozpoczęły.
- Tylko BTTS cały mecz — TAK. Bez BTTS 1. połowy i bez innych rynków.
- Lista dzienna: do 10 zweryfikowanych typów BTTS FT. Z listy bot tworzy dwa duble dnia z czterech najwyżej ocenionych spotkań; pozostałe pozycje pozostają typami pojedynczymi. Minimum 52/100 pkt, przy czym oceny 52–59,9 są wyraźnie oznaczane jako niższa pewność. Bot nie wymyśla typów, jeśli nie ma 10 kandydatów spełniających warunki.
- Zakres kursu Superbet BTTS FT: 1.55–2.40.
- Statystyki BTTS są liczone z bezpłatnych plików CSV Open Matchday: forma sezonowa, dom/wyjazd, ostatnie 5 spotkań, gole zdobywane i tracone, czyste konta oraz mecze bez zdobytej bramki. Gdy dostawca udostępnia dane, model dodatkowo wykorzystuje strzały, strzały celne i rożne jako ograniczone sygnały aktywności ofensywnej. Puste pola statystyczne są traktowane jako brak danych, nigdy jako zero.
- Model łączy wskaźniki BTTS z venue, formę ostatnich meczów i estymację Poissona opartą o gole zdobywane/tracone; ma korektę na wielkość próby. Typ przechodzi tylko przy estymacji co najmniej 60% i przewadze co najmniej 4 punktów procentowych nad prawdopodobieństwem wynikającym z kursu. Minimalna próba: 5 meczów ogółem na zespół i 3 na odpowiednim terenie. Dodatkowo obie drużyny muszą mieć co najmniej 60% BTTS w sezonie, minimum 4/5 BTTS w ostatnich pięciu meczach, co najmniej 50% BTTS w odpowiednim układzie dom/wyjazd, skuteczność strzelania min. 80%, maksymalnie 20% meczów bez gola, maksymalnie 25% czystych kont rywali oraz średnią co najmniej 2.5 gola na mecz.
- Zakres kursów BTTS FT: 1.55–2.40. Brak odpowiedniej próbki, brak potwierdzonej historii obu drużyn w tej samej lidze, brak potwierdzonego rynku lub brak przewagi nad kursem oznacza pominięcie meczu. Bot nie publikuje już typów w trybie awaryjnym opartym wyłącznie na kursie.
- Open Matchday nie publikuje xG ani składów; bot nie udaje, że ma te dane. Szczegółowe statystyki strzałów są dostępne tylko dla części lig/meczów, więc są używane wyłącznie wtedy, gdy istnieje wystarczająca próbka.
- Bot nie wyklucza rozgrywek reprezentacyjnych, w tym UEFA Nations League: terminarz i rynek BTTS FT nadal pochodzą z Superbet. Ponieważ Open Matchday nie udostępnia osobnej historii reprezentacji dla Ligi Narodów, bot nie podstawia historii podobnie nazwanych klubów — takie spotkania są pomijane do czasu uzyskania wiarygodnej historii obu reprezentacji.
- Procent w wiadomości jest estymacją modelu, nie gwarancją trafienia.

## Rozliczanie
Wynik końcowy jest pobierany z plików wynikowych Open Matchday. Typ jest rozliczany tylko wtedy, gdy znaleziony rekord zgadza się z drużynami i datą spotkania. Ponieważ dane są odświeżane raz dziennie, rozliczenie może pojawić się z opóźnieniem do kolejnej aktualizacji zbioru.

## Własna baza BTTS (SQLite)
- `data/btts_history.sqlite3` jest trwałą, lokalną bazą wyników BTTS, budowaną bezpłatnie z Open Matchday, OpenFootball oraz istniejącej bazy azjatyckiej.
- GitHub Actions odświeża ją dwa razy dziennie (03:20 i 15:20 UTC), sprawdza integralność SQLite i zapisuje plik binarny z powrotem do repozytorium.
- Skaner BTTS dołącza lokalną bazę do dotychczasowych źródeł; awaria źródła zewnętrznego nie kasuje zapisanej historii.
- Baza jest uzupełniana, nie czyszczona przy nieudanym pobraniu.

## Harmonogram
GitHub Actions skanuje terminarz co 10 minut i sprawdza nierozliczone typy. Baza BTTS jest odświeżana dwa razy dziennie.

## GitHub Secrets
Wymagane są wyłącznie:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

**Open Matchday nie wymaga żadnego klucza API.**

## Atrybucja
Dane meczowe: [Open Matchday](https://github.com/oladeeayo/open-matchday). Dodatkowe dane zdarzeń: [StatsBomb Open Data](https://github.com/hudl/open-data). Przy publikowaniu analiz opartych na danych StatsBomb należy wskazać StatsBomb jako źródło i użyć ich logo zgodnie z warunkami zbioru. Open Matchday jest udostępniony do użytku niekomercyjnego; projekt wykorzystuje go do prywatnego bota.
