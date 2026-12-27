# Audyt głosów — 2026-12-27

Odczytano publiczne dane arkusza, bieżącą stronę Feedback i lokalną historię. Arkusz oraz historia nie zostały zmienione. Szczegóły surowych wartości `v` i `f`, wierszy duplikatów i zmian snapshotów znajdują się w [JSON audytu](vote_data_audit.json).

## Wyniki

| Mapa | Ustalenie | Źródło problemu | Zalecenie |
|---|---|---|---|
| Goal Hunt - Lagoon A08! | Wiersz 75 ma 3.4/5 i pustą komórkę liczby głosów. Feedback dla tego samego UID podaje 54. Snapshot z 20 grudnia ma 0, a z 21 grudnia 54. | Pusta komórka w arkuszu i zamiana braku na 0 w raporcie. | Zweryfikować komórkę głosów i przywrócić 54 po zatwierdzeniu. Nie liczyć trendu przy braku liczby. |
| Pursuit - Abandoned Playground | Wiersze 115 i 146 mają ten sam UID, odpowiednio 86 i 90 głosów. Feedback podaje 90. W 12 snapshotach UID występuje dwukrotnie. | Duplikat w arkuszu i niejednoznaczna historia. | Po zatwierdzeniu uzgodnić oba wiersze z Feedback i usunąć duplikat. Do tego czasu wykluczać UID z porównań. |
| GHC2! #20 Magnet Chaos | 26 listopada 4.2/5 przy 12 głosach, 18 grudnia 3.5/5 przy 13. Feedback obecnie podaje 3.5/5 i 13. | Sam jeden nowy głos nie wyjaśnia spadku. Możliwa korekta głosów lub błąd danych. | Sprawdzić źródło zmian ocen. Historia nie zawiera pojedynczych głosów. |
| Interstate Valley 2 - City Chase | 26 listopada 3.9/5 i 21 głosów, 5 grudnia 3.7/5 i 22. Feedback podaje 3.7/5 i 22. | Przy zaokrąglonych średnich nie da się dowieść błędu na podstawie tych liczb. | Sprawdzić głosy źródłowe, jeśli dostępne. |
| Goal Hunt - Bullet | UID z wiersza 227 występował już 4 października w historii. Nie ma go w snapshocie 26 listopada. | Etykieta „new” odnosi się do wybranego snapshotu. | Sprawdzać wcześniejszą historię przed uznaniem mapy za nową. |
| UpsideDown [Medium] | UID z wiersza 170 występował 4 października. W snapshocie 26 listopada go nie ma. | Brak w bazie porównania. | Jak wyżej. Nie zmieniać UID na podstawie nazwy. |
| Goal Hunt - 1 block | Wiersze 305 i 306 mają różne UID. Feedback wskazuje UID wiersza 306 i 5 głosów. | Dwie mapy o tej samej nazwie lub nieaktualny wpis. | Zweryfikować obie mapy przed zmianą UID. |
| Flaris by KiKi113 | Wiersze 249 i 313 mają różne UID. Feedback zawiera oba, odpowiednio 25 i 1 głos. | Sama nazwa nie identyfikuje mapy. | Zachować rozróżnienie według UID. |
| Pursuit - actual one block map | Feedback podaje 2.8/5 i 19 głosów dla UID z wiersza 246. | Brak metadanych MX nie dowodzi błędu UID. | Nie uzupełniać autora ani daty na podstawie samej nazwy. |

## Zakres i ograniczenia

- Odczytano 361 wierszy. Znaleziono jeden powtórzony UID w arkuszu i sześć nazw z różnymi UID.
- Nie znaleziono niepustych, nieparsowalnych wartości 5-Star w odczycie gviz. Puste komórki są osobnym problemem. Gviz nie ujawnia treści formuł, więc sam odczyt `v` i `f` nie potwierdza ich obecności.
- Historia zawiera snapshoty z zerową liczbą głosów przy zachowanej średniej. Nie można ustalić przyczyny każdego zapisu bez dzienników uruchomień.
- Wyrenderowana strona 2 raportu PDF pokazuje pełne słowo „Fresh” przy wierszu 20. Nie stwierdzono tam obcięcia.
- Nie wykonano zapisu do Google Sheets ani `git push`.

## Powtórzenie audytu

`python3 pipeline/audit_vote_data.py --feedback-live`
