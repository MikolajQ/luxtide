# Luxtide

[English](README.md) · **Polski**

Jasność ekranu, która podąża za słońcem, dla Linuksa. Luxtide przygasza
ekrany o zmierzchu i rozjaśnia je o świcie: monitory zewnętrzne przez DDC/CI,
ekrany laptopów przez ich podświetlenie, a jeśli masz jedno i drugie, to oba
naraz. W pochmurne dni dodatkowo przyciemnia, a gdy sam ustawisz
jasność, nie wchodzi ci w drogę.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/overview-dark.png">
  <img alt="Okno ustawień: dzisiejsza krzywa jasności z przejściami wokół wschodu i zachodu, godzinowe zachmurzenie oraz poziomy dnia, zmierzchu i nocy" src="docs/screenshots/overview-light.png" width="780">
</picture>

## W skrócie

| | |
|---|---|
| **Według słońca** | Przejścia wokół wschodu i zachodu albo jasność zależna od wysokości słońca. Ten drugi tryb sam dopasowuje się do pory roku i działa nawet za kołem podbiegunowym. Położenie słońca liczone jest lokalnie. |
| **Równo dla oka** | Przejścia mają kształt dobrany pod wzrok, nie pod sprzęt: domyślnie krzywa geometryczna, więc zmierzch nie trzyma pełnej jasności przez godzinę, by potem nagle zgasnąć. |
| **Pogoda** | Do 70 % mniej światła przy pełnym zachmurzeniu (do ustawienia, można wyłączyć), z prognozy [Open-Meteo](https://open-meteo.com). Ku nocy efekt wygasa. |
| **Monitory i laptopy** | Monitory zewnętrzne przez DDC/CI (`ddcutil`); ekrany laptopów przez GNOME, KDE Plasma albo logind, więc suwak i klawisze pulpitu dalej działają. Bez roota. |
| **Podświetlenie klawiatury** | Za dnia wyłączone, w nocy (albo w wybranych godzinach) włączone na ostatnio wybranym poziomie, opcjonalnie gaśnie, gdy nie piszesz. Współpracuje z tym, co z podświetleniem robią GNOME i Plasma. |
| **Decydujesz ty** | Ręcznie ustawiony poziom obowiązuje do następnej fazy dnia. Pauza na dowolny czas albo do wybranej godziny. W GNOME i Plasmie klawisze jasności zmieniają ją własnym, drobniejszym krokiem Luxtide. |
| **Trzy sposoby obsługi** | Ikona w zasobniku albo widżet panelu Plasmy, okno ustawień w GTK 4 z krzywą do przeciągania i polecenia `luxtide` oraz `dim`. Wszystko przez jedno API D-Bus. |
| **Lokalizacja jednym kliknięciem** | Usługa lokalizacji pulpitu, wyszukiwarka miejscowości albo mapa. Bez nich: miasto odniesienia twojej strefy czasowej. |
| **Startuje z sesją** | Wpis autostartu XDG dla każdego pulpitu, z systemd albo bez. |
| **Odporny na kapryśne monitory** | Powtarzane zapisy, ponowne ustawienie po wybudzeniu, wycofanie się, gdy monitor przestaje odpowiadać. Szczegóły: [Why so many writes?](README.md#why-so-many-writes) |

## Zrzuty ekranu

<table>
<tr>
<td width="50%" valign="top">

**Znajdź moje położenie**: usługa lokalizacji pulpitu, wyszukiwarka albo
kliknięcie w mapę (OpenStreetMap).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/location-dark.png">
  <img alt="Okno lokalizacji z polem wyszukiwania i mapą" src="docs/screenshots/location-light.png">
</picture>

</td>
<td width="50%" valign="top">

**Co postanowił i dlaczego**, z wiersza poleceń:

```text
$ luxtide status
Jasność 15 %  (automatycznie, noc)
  następnie    16 % o 06:06
  słońce       wschód 07:02, zachód 15:49
  położenie    50.0614, 19.9366 (wyszukiwanie miejscowości: Kraków)
  pogoda       zachmurzenie 100 %, +0 % (aktualizacja 18:06)
  ekran        DEL DELL P2422H (DP-1): 15 %
               [ddcutil on /dev/i2c-7]
  ekran        Built-in display (amdgpu_bl1): 15 %
               [amdgpu_bl1 via logind]
```

</td>
</tr>
</table>

<details>
<summary>Wszystkie ustawienia</summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/settings-dark.png">
  <img alt="Wszystkie sekcje okna ustawień rozwinięte: poziomy, przejścia, pogoda, lokalizacja, ekrany, monitory DDC/CI, podświetlenie laptopa, ogólne" src="docs/screenshots/settings-light.png" width="780">
</picture>

</details>

Interfejs jest na razie tylko po angielsku.

## Szybki start

```sh
yay -S luxtide-git        # Arch Linux i pochodne, z AUR
yay -S ddcutil            # dla monitorów zewnętrznych; potem raz uruchom ponownie
luxtide autostart         # uruchom teraz; kolejne logowania uruchomią go same
luxtide-settings          # ustaw lokalizację i poziomy
```

Aktualizacje: `yay -Syu --devel`. Na innych dystrybucjach zainstaluj
[wymagania](#wymagania), a potem w katalogu z kodem `make install-user`.
`luxtide status` pokazuje, co demon postanowił, a `luxtide displays`, co
znalazł.

## Wymagania

- Linux z sesją D-Bus; systemd jest opcjonalny
- Python 3.11+, PyGObject i pycairo; GTK 4 dla okna ustawień
- `ddcutil` dla monitorów zewnętrznych. Jego pakiet zwykle przynosi resztę:
  regułę udev, która daje zalogowanemu użytkownikowi dostęp do `/dev/i2c-*`
  karty graficznej (działa od następnego uruchomienia komputera), i moduł
  `i2c-dev`. Gdzie reguły brak, wystarczy dołączyć do grupy `i2c`. Ekrany
  są wykrywane bez `ddcutil`, więc kiedy czegoś brakuje, `luxtide status`
  i okno ustawień mówią czego
- Ekrany laptopów nie potrzebują niczego więcej: zapis idzie przez pulpit
  (GNOME 49+, Plasma 6) albo przez logind, bez roota
- Ikona w zasobniku potrzebuje hosta: KDE Plasma, XFCE, Cinnamon, waybar
  i inne mają go wbudowanego. GNOME potrzebuje rozszerzenia *AppIndicator and
  KStatusNotifierItem Support*.
- Opcjonalnie: GeoClue dla *Użyj położenia tego komputera* i libshumate dla
  mapy w oknie lokalizacji

## Obsługa

| | |
|---|---|
| `dim 40` | 40 % do następnej fazy dnia |
| `dim +10`, `dim -10` | jaśniej albo ciemniej o 10 punktów |
| `dim up`, `dim down` | jeden krok, jak klawisze jasności; na komputerze z monitorem zewnętrznym warto przypiąć do nich skróty |
| `dim pause 45m`, `dim pause 21:30`, `dim pause phase` | zatrzymaj harmonogram; bez argumentu do wznowienia |
| `dim resume` | powrót do harmonogramu |
| `dim -c 60` | kontrast DDC, jednorazowo (harmonogram nigdy nie zmienia kontrastu) |
| `luxtide profile 2026-12-21` | krzywa dla wybranego dnia |
| `luxtide weather` | używana prognoza |
| `luxtide keyboard on`, `off`, `2` | podświetlenie klawiatury do najbliższej planowej zmiany; `auto` oddaje je harmonogramowi |
| `luxtide-settings` | okno ustawień |

**Menu w zasobniku:** gotowe poziomy, *Wstrzymaj* z konfigurowalnymi czasami
oraz *Własny czas…* na dowolny czas albo do godziny, *Wróć do harmonogramu*.
*Jaśniej*, *Ciemniej* i kółko myszy nad ikoną zmieniają jasność o jeden krok:
domyślnie 20 % bieżącego poziomu, co najmniej 1 punkt (`[levels] step`).
Dzięki temu kroki wyglądają równo, a przy samym dole są drobne. Środkowy
przycisk włącza i wyłącza pauzę.

*Pokazuj procent* (`[tray] show_level`) pokazuje poziom na panelu.
Rozszerzenie AppIndicator w GNOME i wskaźniki Ayatana wyświetlają go obok
ikony. Plasma, XFCE, Cinnamon, LXQt, waybar i inne pokazują same ikony, i to
kwadratowe, więc tam ikona i liczba dzielą kwadrat: symbol mały w lewym
górnym rogu, liczba w prawym dolnym, w kolorze tekstu panelu Plasmy, a gdzie
indziej białe z ciemną obwódką. Symbole są z GNOME (Adwaita), rysuje je
librsvg; bez niej zostaje sama liczba. Bez procentu Plasma i LXQt dostają tak
samo narysowany sam symbol, bo ich motywy ikon mogą go nie mieć.

**W Plasmie widżet na panelu** pokazuje je po gnome'owemu, obok siebie:
prawy przycisk na panelu, *Dodaj elementy interfejsu…*, *Luxtide*.
Kliknięcie otwiera sterowanie (suwak jasności, pauza, ustawienia), kółko
zmienia jasność o krok, środkowy przycisk przełącza pauzę, jak na ikonie
w zasobniku; *Ukryj tę ikonę* w menu zasobnika zostawia sam widżet. To czysty
QML: demon sam wysyła zmiany, więc widżet niczego nie odpytuje i nie ma
żadnego timera.

**Okno ustawień** stosuje każdą zmianę od razu. Poziomy i długość przejść
ustawisz, przeciągając uchwyty na wykresie, a *Wypróbuj* pokaże wybrany poziom na
ekranach przez kilka sekund.

## Start przy logowaniu

Wpis autostartu to zwykły wpis XDG, który czytają GNOME, Plasma, XFCE,
Cinnamon, MATE i LXQt, z systemd albo bez. Jest włączony domyślnie. Wyłączysz
go przełącznikiem **Uruchamiaj po zalogowaniu** w menu zasobnika lub w oknie ustawień,
w ustawieniach autostartu pulpitu albo poleceniem `luxtide autostart --off`
(`--on` włącza z powrotem).

Pod systemd wpis uruchamia jednostkę użytkownika `luxtide` i włącza ją tak,
by od następnego logowania startowała razem z wczesnymi usługami sesji,
jeszcze przed powłoką pulpitu. Laptop odtwarza przy starcie jasność
z poprzedniej sesji, a Luxtide poprawia ją od razu, gdy tylko pojawi się
interfejs jasności pulpitu. Pulpit czeka na Luxtide tylko na laptopie, kilka
dziesiątych sekundy; na pozostałych komputerach startuje od razu.

sway, Hyprland i niri nie czytają wpisów autostartu: uruchom
`luxtide autostart` z ich konfiguracji.

## Konfiguracja

Plik `~/.config/luxtide/config.ini`. Każdy klucz jest opisany w
[`config/config.example`](config/config.example), a demon wczytuje plik od
razu po zmianie. Sekcje dla pojedynczych monitorów, nazwane modelem z EDID
(zobacz `luxtide displays`), mogą przesunąć poziom danego monitora
i nadpisać dowolne ustawienie DDC:

```ini
[display:SAM-SMBX2231]
offset = -5
repeats = 3
wake_burst = yes
```

## Lokalizacja

Słońce nie wymaga dużej dokładności: kilometr na wschód lub zachód przesuwa
wschód słońca o około cztery sekundy, więc miasto odniesienia strefy
czasowej, używane do czasu ustawienia czegoś lepszego, trzyma godziny
z dokładnością do pół godziny. Pogoda wymaga więcej, dlatego korekta
pogodowa czeka, aż ustawisz prawdziwą lokalizację.

**Znajdź moje położenie…** w oknie ustawień oferuje trzy sposoby:

- **Użyj położenia tego komputera** pyta GeoClue, usługę lokalizacji pulpitu.
  Z Wi-Fi zwykle trafia z dokładnością do kilkudziesięciu metrów; na kablu
  zna tylko przybliżenie z adresu IP i to mówi.
- **Wyszukiwarka** miejscowości (geokodowanie Open-Meteo) daje środek
  miejscowości, co dla pogody wystarcza.
- **Mapa** (OpenStreetMap) pokazuje wynik; kliknięcie przesuwa kropkę
  w dokładne miejsce.

**Aktualizuj na bieżąco** przydaje się w laptopach: demon pyta GeoClue przy
starcie, po wybudzeniu i przy zmianie sieci, przyjmuje tylko wyniki
dokładniejsze niż 3 km i zapisuje dopiero przesunięcia o co najmniej 1 km.
Bez okna:

```sh
luxtide locate --search Kraków --pick 1 --save
luxtide locate --follow on
```

**Prywatność:** każdy sposób wysyła coś tylko wtedy, gdy go użyjesz. Usługa
lokalizacji sprawdza widoczne sieci Wi-Fi w BeaconDB, wyszukiwarka wysyła
wpisaną nazwę do Open-Meteo, a mapa pobiera kafelki z openstreetmap.org.

## Pogoda

Przy `[weather] enabled = yes` (domyślnie) poziom z harmonogramu jest
mnożony przez

    1 − siła × zachmurzenie × dzienność

gdzie `dzienność` wynosi 0 na poziomie nocnym i 1 na dziennym. Korekta
wygasa więc o zmierzchu, a chmury nigdy nie zejdą poniżej poziomu nocnego.
Prognoza jest pobierana co godzinę (nad Europą Środkową Open-Meteo podaje
model ICON-D2, przeliczany co trzy godziny), w nocy wcale. Przy braku sieci
używana jest zapisana prognoza.

**Prywatność:** Open-Meteo dostaje tylko współrzędne zaokrąglone do 0,01°
(około 1 km).

## Laptopy

Luxtide steruje wbudowanym ekranem przez interfejs pulpitu, więc suwak,
wskaźnik na ekranie i przygaszanie przy bezczynności pozostają spójne:

| Pulpit | Sposób |
|---|---|
| GNOME 49 i nowsze | automatyczny cel jasności powłoki, `org.gnome.Shell.Brightness` |
| KDE Plasma 6 | `org.kde.ScreenBrightness` |
| pozostałe (sway, Hyprland, niri, XFCE…) | logind `Session.SetBrightness` |

GNOME i Plasma zgłaszają naciśnięcia klawiszy jasności. Przy pojedynczym
naciśnięciu Luxtide zastępuje krok pulpitu (5 %) własnym i trzyma wynik do
następnej fazy dnia; krok pulpitu widać przez chwilę (w GNOME ok. 0,15 s).
Przytrzymany klawisz albo kilka szybkich naciśnięć zachowuje kroki pulpitu. Zasobnik
i okno ustawień pokazują wtedy ten poziom jako ręczny, z *Back to schedule*. Zmiana
w czasie bezczynności to przygaszanie pulpitu, którego Luxtide nie rusza.
W GNOME wskaźnik na ekranie pokazuje skalę powłoki, a nie faktyczną jasność.
Przy logowaniu powłoka GNOME ustawia ekran na swoją zapamiętaną skalę, zanim
dostanie poziom od Luxtide; w nocy mogłoby to być na moment 55 % zamiast 15 %.
Luxtide startuje przed powłoką i, póki ta nie działa, wpisuje w jej zapisany
stan (`~/.local/share/gnome-shell/brightnesses`, tylko wpis wbudowanego
ekranu) poziom, który zaraz ustawi, więc ekran od razu startuje właściwie.
Pełny opis w [wersji angielskiej](README.md#laptops).

> Obsługa laptopów jest przetestowana na symulowanych urządzeniach i kilku
> prawdziwych maszynach. Zgłoszenia mile widziane: wszystko, co potrzebne,
> zbiera `tools/collect-diagnostics.sh`.

Żeby dokładnie zobaczyć, co robią klawisze jasności, demon może je śledzić:
każde naciśnięcie, zapis i decyzja oraz surowa wartość ekranu trafiają do
`~/luxtide-trace-HOST.txt`. Śledzenie odczytuje ekran 5 razy na sekundę, co
kosztuje baterię, więc działa tylko na żądanie:

```sh
systemctl --user set-environment LUXTIDE_TRACE=1    # albo: luxtide daemon --trace
systemctl --user restart luxtide
```

Kończy się z sesją albo po `systemctl --user unset-environment LUXTIDE_TRACE`
i ponownym restarcie.

## Podświetlenie klawiatury

Luxtide może wyłączać podświetlenie klawiatury laptopa o wschodzie słońca i
włączać je o zachodzie, z przesunięciem do trzech godzin w każdą stronę,
albo w wybranych godzinach (na przykład od 16:00 do 9:00 w ciemnym pokoju).
Włącza je na poziomie ostatnio ustawionym klawiszami; przy włączeniu funkcji
przyjmuje poziom, który podświetlenie ma w tej chwili. Zmiana klawiszem
obowiązuje do najbliższej planowej zmiany; gdy podświetlenie świeci, staje
się też poziomem na kolejne noce.

*Gaśnie przy bezczynności* dodatkowo gasi podświetlenie po 12 s (do
zmiany) bez pisania i ruchu myszą, do pierwszego dotknięcia. Ustawione na
*Automatycznie* działa, chyba że klawiatura robi to już sama: laptopy Della
podają to w `/sys/class/leds/*::kbd_backlight/stop_timeout` i wtedy Luxtide
zostawia to im. Innych wygaszeń przez firmware, na przykład ustawionych
w BIOS-ie, system nie widzi; tam wybierz *Nie*.

Funkcja jest wyłączona, dopóki jej nie włączysz. Gdy usługa wykryje
podświetlenie klawiatury, raz o to zapyta, z opcją *Nie pytaj więcej*.
Później: okno ustawień, sekcja *Podświetlenie klawiatury*, albo
`[keyboard]` w pliku konfiguracji.

Działa każde podświetlenie, które udostępnia UPower
(`org.freedesktop.UPower.KbdBacklight`, dioda `*::kbd_backlight`), czyli w
większości laptopów. Dwa rodzaje nie działają: klawiatury RGB sterowane
narzędziami producenta oraz podświetlenie, którym rządzi wyłącznie firmware
(klawisz Fn obsługiwany przez kontroler bez wiedzy systemu). W takim
przypadku okno ustawień pisze, że nie znalazło podświetlenia.

Czas bezczynności pochodzi z Muttera w GNOME, a gdzie indziej z protokołu
Wayland `ext-idle-notify-v1`: Plasma 6, sway, Hyprland, niri i inne. Na X11
i w kompozytorach bez tego protokołu *Gaśnie przy bezczynności* nie działa;
reszta tak.

Co trzeba zmienić w pulpicie, żeby nie było konfliktów:

- **GNOME:** nic. Luxtide zmienia podświetlenie przez gsd-power, więc
  przygaszanie przy bezczynności, klawisze i suwak w szybkich ustawieniach
  działają po staremu.
- **Plasma:** w profilach zasilania (Ustawienia systemowe, *Zarządzanie
  energią*) wyłącz *Jasność klawiatury*. Inaczej Plasma ustawia ją przy
  każdej zmianie zasilania i przy logowaniu, a Luxtide chwilę później
  przywraca swój poziom, więc podświetlenie mignie. Okno ustawień ostrzega o
  tym i otwiera tę stronę.

Jak Luxtide rozróżnia zmiany w [wersji angielskiej](README.md#keyboard-light).

## Język

Program mówi po polsku, gdy sesja jest po polsku, a poza tym po angielsku.
Tłumaczenia są w `po/pl.po` (program) i `po/plasma/pl.po` (widżet Plasmy);
jak je uaktualnić, opisuje [wersja angielska](README.md#development).

## Dla zaawansowanych

Po angielsku: [API D-Bus](README.md#d-bus-api),
[dlaczego tyle zapisów do monitora](README.md#why-so-many-writes),
[rozwój i testy](README.md#development).

## Licencja

MIT
