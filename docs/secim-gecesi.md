# Seçim gecesi takip listesi

Bu sayfa, programı çalıştıracak kişiler içindir. Python’un yüklü olması yeter. Geri kalanı aşağıdaki sırayla yapın.

Grup sayısı **bilgisayar açılmadan önce** kararlaştırılır. Gece yarısında değiştirilmez. Programa bir kez başlayınca numara klasöre yazılır; başka bir numarayla açılırsa program durur.

---

## 1. Kaç internet hattı var?

Sayılan şey bilgisayar değil, **ayrı internet**tir. TSE her hatta saniyede yaklaşık 60 indirmeye izin verir. Aynı ev wifi’sindeki iki laptop tek hat sayılır ve hız ikiye katlanmaz.

Başlamadan önce herkes şu komutu çalıştırır ve çıkan numarayı gruba yazar:

```bat
curl https://api.ipify.org
```

İki kişide aynı numara varsa o ikisi aynı hattadır. Yalnız biri programı çalıştırır. Telefonun kendi interneti (hotspot) ayrı bir hat olabilir; yine de numaraları karşılaştırın, aynıysa saymayın.

| Elinizdeki ayrı hat | Kullanın | Ne beklenir |
|---|---|---|
| 1 | 1 grup | İş biter. Yoğun yarım saatte indirme yaklaşık bir saat geriden gelir. |
| 2 | 2 grup | 2022’deki en hızlı dalgayı yakalar. Payı dardır. |
| 3 veya daha fazla | **3 grup** | Rahat plan. Dördüncü hat yedek kalsın. |

Üçten fazla grup açmayın. Açılan her numaranın başında bütün gece bir program durmak zorundadır. 4 deyip 3 kişi çalıştırırsanız dördüncü pay hiç inmez.

Yedek laptop veya yedek hotspot’u baştan bir numaraya bağlamayın. Biri kapanırsa yedek, kapanan kişinin numarasını devralır. Buna aşağıda bakın.

---

## 2. Numarayı bu tabloya yazın

Gruptaki herkes aynı **toplam**ı kullanır. Bu, çizginin sağındaki sayıdır. Soldaki sayı yalnız o kişiye aittir ve 0’dan başlar.

Üç hat için tablo şöyledir. İsimleri siz doldurun. İki hat varsa sağ taraf `2` olur ve üçüncü satır silinir. Tek hat varsa kimse numara yazmaz; aşağıdaki “tek kişi” komutunu kullanır.

| Kişi | Komuttaki numara | Klasör | İnternet numarası (`curl` çıktısı) |
|---|---|---|---|
| | `0/3` | `data_r2_shard0of3` | |
| | `1/3` | `data_r2_shard1of3` | |
| | `2/3` | `data_r2_shard2of3` | |

Kontrol:

- Sağdaki sayı herkeste aynı. Üç kişide `3`, iki kişide `2`.
- Soldaki sayılar `0`, `1` ve `2`. Atlama yok. İki kişi aynı sol sayıyı almaz.
- `1/3` ile `1/4` karıştırılmaz. Sağ taraf değişirse sandıklar başka türlü bölünür ve bazıları boşta kalır.

Bu tabloyu gece bitene kadar değiştirmeyin.

---

## 3. Her bilgisayarda bir kez kurulum

Proje klasörü, içinde `requirements.txt` olan klasördür. Komutları **cmd** penceresine yapıştırın (PowerShell değil).

```bat
cd "C:\Users\golat\Documents\cursor genel\brazil_election"
python --version
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python -m pip install -e .
```

`python --version` bir sürüm yazdırmalı. `pip` tek başına çalışmaz; yukarıdaki `python -m pip` doğrudur.

Kurulum bitince satırın başında `(.venv)` görünür. Pencereyi kapatırsanız ertesi sefer yalnız şunu çalıştırmanız yeter:

```bat
cd "C:\Users\golat\Documents\cursor genel\brazil_election"
.venv\Scripts\activate.bat
```

Diskte boş **100 GB** kalsın. Program daha az boş yerde uyarır. Laptopu prize takın. Uyku ve kapak kapatma indirmeyi keser.

Saat TSE’den 2 saniyeden fazla sapmasın. Yönetici olarak açılmış bir pencerede:

```bat
w32tm /resync
```

---

## 4. Seçim gecesi komutu

Sonuçlar Brezilya saatiyle 17:00’den sonra gelir. Bu, Türkiye saatiyle **23:00**’tür. Programı daha erken açabilirsiniz. Sandıklar hazır olana kadar bekler; bu normaldir.

Herkes **kendi satırını** çalıştırır. `Adınız` yerine tablodaki kısa adı yazın (boşluksuz).

Birinci kişi:

```bat
python -m tse_scraper run --shard 0/3 --node-id Adiniz -y
```

İkinci kişi:

```bat
python -m tse_scraper run --shard 1/3 --node-id Adiniz -y
```

Üçüncü kişi:

```bat
python -m tse_scraper run --shard 2/3 --node-id Adiniz -y
```

Tek kişi, tek hat:

```bat
python -m tse_scraper run -y
```

Pencere açık kalır. Kapatmak indirmeyi durdurur.

Açılışta şuna benzer bir kutu görürsünüz:

```text
node_id   : Adiniz
shards    : 0/3 (N=3)
```

`shards` satırının ekran görüntüsünü gruba atın. Herkeste `N=` aynı olmalı. Soldaki sayılar birbirinden farklı olmalı.

Sonra her dakika şunlar gelir:

```text
Checking the list for shard 0/3
List unchanged. 0 receipts need downloading. No section on this shard is ready yet.
```

Saat 23:00’ten önce “no section is ready yet” görmek doğrudur. Sonuçlar düşünce sayı artar ve `Downloaded ...` satırları akar. İş bitince dakika özeti şunu der:

```text
0 receipts need downloading. All ... ready sections on this shard are saved.
```

`WARNING` ile başlayan satır bir hatadır. Adres ve sebep orada yazar. Bir iki tane olursa program sonra tekrar dener. Dakikalarca sürerse metni gruba yapıştırın.

---

## 5. Program durursa

Aynı bilgisayarda **aynı komutu** tekrar çalıştırın. Aynı numara, aynı klasör. İnen sandıkları baştan indirmaz.

Numarayı veya klasörü değiştirmeyin. Program eski numarayı hatırlar ve uyuşmazsa açılmaz.

Bilgisayar hiç açılmıyorsa yedek makine o kişinin numarasını devralır:

1. Bozulan bilgisayarın klasörünün **tamamını** kopyalayın. `archive.sqlite3` yetmez. Yanındaki `archive.sqlite3-wal` ve `archive.sqlite3-shm` dosyaları da gelsin. Son dakikalar o dosyalarda kalabilir.
2. Kopyayı yedek bilgisayara, örneğin `C_copy` diye bir klasöre koyun.
3. Yedek bilgisayarda, kapanan kişinin numarasıyla şunu çalıştırın. Örnek üçüncü kişiyse `2/3`:

```bat
python -m tse_scraper run --shard 2/3 --node-id Yedek -y --seed-from C_copy --data-dir data_r2_shard2of3_takeover
```

Diğer kişiler kendi numaralarında çalışmaya devam eder. Onlara yeni numara vermeyin.

---

## 6. Ertesi sabah

Üç klasörü tek bilgisayarda yan yana koyun. Sonra:

```bat
python -m tse_scraper merge merged.sqlite data_r2_shard0of3 data_r2_shard1of3 data_r2_shard2of3
```

Biri yedekten devam ettiyse onun klasörünü de listenin sonuna ekleyin. `merged.sqlite` daha önce varsa komut durur; dosyayı silmeyin, yeni bir ad kullanın.

Klasörlerin kendisini silmeyin. Birleştirme oy tablosunu toplar. İndirilen dosyalar kendi klasörlerinde kalır.
