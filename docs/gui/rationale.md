# ForemanKit – nowy panel: uzasadnienie projektu (propozycja do akceptacji)

## Problem z obecnym panelem
Jeden długi słup (~25 sekcji) w kolejności powstawania funkcji: rzadkie rzeczy (parowanie, parametry llama, zapora)
leżą obok codziennych (limit Claude, gałęzie do scalenia). Stan jest rozproszony, tipy "?" chowają wyjaśnienia,
scalania w ogóle nie ma w GUI, a pauzy i błędy znikają jako wpis na pasku stanu po 6 s.

## Architektura informacji (5 ekranów, kolejność = częstość)
1. **Przegląd** (start): limit Claude 5 h + tydzień, skrzynka "Czeka na Ciebie" (gałęzie do przeglądu/scalenia,
   pauzy wykonawców, problemy konfiguracji – każda pozycja z jedną akcją), dwa główne przełączniki
   (delegacja, przebiegi agentów) z chipami wykonawców, liczby dnia, ostatnia aktywność.
2. **Agenci**: bieżąca partia (zadania ze statusami raportu), wykonawcy (Codex/opencode/agy: przełącznik, pauza,
   "Spróbuj teraz", sloty, dziś/limit), nowe zadanie (plan, autopilot, pytanie tylko-do-odczytu), historia
   (wskaźnik czystych scaleń, recenzje modeli, ostatnie przebiegi).
3. **Węzły**: ten komputer (rola, serwer, model, GPU), laboratorium (węzły, poziom danych, priorytet, auto/wł./wył., test),
   parowanie (pokaż kod / znajdź i dołącz), Kaggle, ręczne dodanie.
4. **Limity** (budżet i zużycie): Claude szczegółowo ze znacznikiem, okno kontekstu modelu lokalnego, wydatki
   delegacji i orkiestratora vs limity (edytowalne), 7 dni, dziś wg celu, pass@1/pass@3 wg rodzaju, ceny (zwinięte).
5. **Ustawienia**: orkiestrator i eskalacja, źródła delegacji i nadzorca, folder i dane, nocny przebieg,
   model lokalny (zaawansowane), profil i język, diagnostyka (router, pliki, logi, problemy).
Poza panelem: **pasek stanu VS Code** ("42% · tydz. 61% · 2 do scalenia") i **plakietka** na ikonie kasku – stan bez
otwierania panelu. Ten sam webview otwiera się też jako **karta edytora** (szeroki układ).

## Kluczowe przepływy
- **Plan → partia → przegląd → scalanie**: Agenci › Nowe › Cel → "Przygotuj plan" (agent-plan) → przegląd zadań i
  lead_items.md → "Uruchom partię" → wiersze zadań → Diff / Recenzja innym modelem / Scal… / Odrzuć….
- **Scalanie** (jedyna akcja zmieniająca repo): arkusz potwierdzenia w miejscu, z faktami (gałąź → main, pliki,
  +/−, wynik sprawdzenia, autor vs recenzent i dostawcy, uwagi), bramką "Przeczytałem diff" gdy WYMAGA RECENZJI,
  werdyktem (czysto / po poprawce + blokery), opcją ponownego sprawdzenia, równoważnym poleceniem `fk agent-merge`
  do skopiowania i przyciskiem nazwanym konkretnie ("Scal gateway-hook do main"). Push nie istnieje w GUI.
- **Pauza limitu**: widoczna w Przeglądzie i u wykonawcy z godziną i próbą n/4; "Spróbuj teraz" = jeden przebieg sondujący;
  zadania `waiting` mają "Wznów partię" (--resume, zaliczone pominięte).
- **Parowanie**: dwie wyraźne ścieżki ("Dodaj inny komputer" = kod z odliczaniem; "Dołącz ten komputer" = znajdź →
  wpisz kod). Zastąpienie innego klucza laboratorium = potwierdzenie destrukcyjne.

## Decyzje
- Zakładki zamiast wielu widoków VS Code: jeden webview, jeden cykl odświeżania, stan zakładek zachowany. Wąsko: pasek
  5 zakładek z ikoną i etykietą u góry; od ~720 px (karta edytora) pionowa nawigacja i siatka 2 kolumn (container queries).
- Status zawsze kształtem i tekstem (ikona + słowo), nie samym kolorem; kolor semantyczny oddzielony od akcentu.
- Wyjaśnienia jako stały, krótki opis pod kontrolką zamiast "?"; dłuższe w dokumentacji.
- Bezpieczeństwo akcji: scalanie/odrzucenie/zastąpienie klucza/tryb bezpośredni (przeładowanie) = potwierdzenie z
  konsekwencjami; przełączniki = natychmiast + komunikat "Cofnij"; "Odczytaj limit" pokazuje koszt (~9 s, oficjalny klient)
  i wiek ostatniego odczytu, żeby nie klikać bez potrzeby.
- Prywatne dane nigdy nie trafiają do agentów: opcja "private" jest widoczna, ale wyłączona z powodem.
- Kolory i fonty z tokenów VS Code (`--vscode-*`) – motyw jasny/ciemny/wysoki kontrast działa sam; makieta mapuje tokeny.
- Dostępność: role tab/switch/meter, strzałki w pasku zakładek, widoczny focus, aria-live dla komunikatów, kontrast ≥ 4.5:1,
  cele kliknięcia ≥ 26 px (standard VS Code).
- Teksty: polski domyślnie, katalog `vscode.l10n` / `package.nls.pl.json`, bez sklejania zdań, liczby mnogie wg reguł
  PL (1 zadanie, 2 zadania, 5 zadań), formaty liczb i walut z Intl; układ zostawia ~30% zapasu na dłuższe tłumaczenia.

## Kompromisy
- Zakładki chowają część stanu; rekompensuje to skrzynka "Czeka na Ciebie", pasek stanu i plakietki na zakładkach.
- Uruchamianie planu/autopilota z GUI jest nowe (dziś robi to prowadzący Claude przez `fk`); GUI pokaże polecenie i
  uruchomi je w widocznym terminalu – bez ukrytych procesów.
- Diff otwieramy w natywnym widoku różnic VS Code, nie w webview (lepszy, ale wyjście z panelu).

## Co odpada lub się przenosi
- Wykres GPU w nagłówku → szczegóły "Ten komputer". "Sterowanie ręczne" (rola, router) → Węzły i Diagnostyka.
- Ceny, parametry modelu, myślenie wg poziomu wysiłku → sekcje zwinięte. Tipy "?" → opisy stałe.
- Tylko w CLI (bez GUI): check, regress, models, review plików, delegate ręczny, kaggle estimate/push, sessions (w GUI
  tylko jedna liczba: delegacji na 100 żądań).
