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

Proje klasörü, içinde `requirements.txt` olan klasördür. O klasörde **cmd** açın ve komutları yapıştırın (PowerShell değil).

```bat
python --version
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python -m pip install -e .
```

`python --version` 3.11 veya daha yeni yazmalı. `pip` tek başına çalışmaz; yukarıdaki `python -m pip` doğrudur.

Kurulum bitince satırın başında `(.venv)` görünür. Pencereyi kapatırsanız ertesi sefer proje klasöründe cmd açıp yalnız şunu çalıştırmanız yeter:

```bat
.venv\Scripts\activate.bat
```

Diskte boş **30 GB** kalsın. Program daha az boş yerde uyarır. Laptopu prize takın. Uyku ve kapak kapatma indirmeyi keser.

Saat TSE’den 2 saniyeden fazla sapmasın. Yönetici olarak açılmış bir pencerede:

```bat
w32tm /resync
```

---

## 4. Seçim gecesi komutu

Sonuçlar Brezilya saatiyle 17:00’den sonra gelir. Bu, Türkiye saatiyle **23:00**’tür. Programı daha erken açabilirsiniz. Sandıklar hazır olana kadar bekler; bu normaldir.

Herkes **kendi satırını** çalıştırır. `Adınız` yerine tablodaki kısa adı yazın (boşluksuz).

Program açılınca dosyaların nereye ineceğini sorar. Önerilen klasörün tam yolunu ve o diskteki boş yeri, indirme başlamadan yazar. Enter’a basarsanız o klasör kullanılır. Başka bir disk istiyorsanız yolu yazın. Seçtiğiniz yer için boş yeri tekrar gösterir. 30 GB’tan azsa uyarır ve devam edip etmeyeceğinizi sorar.

Birinci kişi:

```bat
python -m tse_scraper run --shard 0/3 --node-id Adiniz
```

İkinci kişi:

```bat
python -m tse_scraper run --shard 1/3 --node-id Adiniz
```

Üçüncü kişi:

```bat
python -m tse_scraper run --shard 2/3 --node-id Adiniz
```

Tek kişi, tek hat:

```bat
python -m tse_scraper run
```

Pencere açık kalır. Durdurmak ve yeniden açmak bir sonraki bölümdedir. Pencereyi çarpıdan kapatmayın.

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

Saat 23:00’ten önce “no section is ready yet” görmek doğrudur. Sonuçlar düşünce sayı artar ve `Downloaded ...` satırları akar. Kendi kuyruğunuz boşken program, kullanılmayan hızı başka numaraların hazır sandıklarından rastgele doldurur. Bunlar `Downloaded sample ...` diye yazılır. Kendi sandıklarınız her zaman önce iner. İş bitince dakika özeti şunu der:

```text
0 receipts need downloading. All ... ready sections on this shard are saved.
```

Kayıtlı sandıklar da arada bir yeniden yoklanır. TSE saati değiştirmeden yeni bir sonuç koyduysa o iner. Kuyruk doluyken bu bakış bekler. `Revision pass:` satırı onu anlatır. Aynı dosya ikinci kez inmez.

`WARNING` ile başlayan satır bir hatadır. Adres ve sebep orada yazar. Bir iki tane olursa program sonra tekrar dener. Dakikalarca sürerse metni gruba yapıştırın.

---

## 5. Durdurmak ve yeniden açmak

Programı `Ctrl+C` ile durdurun. Pencereyi çarpıdan kapatmayın.

Durunca program, klasörün yanına **tek bir zip** yazmaya başlar. Bu dosya o bilgisayarın bütün arşividir. Bitince son satırda tam yolunu yazar:

```text
Zip ready: C:\...\data_r2_shard0of3.zip (4.2 GB)
```

O satırdaki yolu kopyalayın. Gönderilecek dosya budur.

Zip bitmeden, program hâlâ açıkken klasörü elle sıkıştırmayın. O zip son dakikaları kaçırabilir.

İkinci `Ctrl+C` zip’i keser. Klasör yerinde kalır.

Üç durum vardır. Karıştırmayın.

### Aynı bilgisayarda hemen devam

Zip’i beklemeyin. İnen sandıklar klasördedir.

1. `Ctrl+C`
2. Zip başladıysa bir kez daha `Ctrl+C`
3. **Aynı komutu** tekrar çalıştırın. Aynı numara, aynı klasör. İnen sandıklar baştan inmez.

Bir sonraki duruşta zip yazmasın derseniz komutun sonuna `--no-zip` ekleyin:

```bat
python -m tse_scraper run --shard 0/3 --node-id Adiniz --no-zip
```

Numarayı veya klasörü değiştirmeyin. Program eski numarayı hatırlar ve uyuşmazsa açılmaz.

### Bilgisayar açılmıyor

Ekranda `Zip ready:` göründüyse yalnız o zip’i yedek bilgisayara gönderin.

Zip yoksa klasörün tamamını kopyalayın. `archive.sqlite3` yetmez. Yanındaki `archive.sqlite3-wal` ve `archive.sqlite3-shm` de gelsin. Son dakikalar orada kalabilir. Kopyayı yedek bilgisayarda `C_copy` gibi bir klasöre koyun.

Yedek bilgisayarda, kapanan kişinin numarasıyla açın. Örnek üçüncü kişiyse `2/3`:

```bat
python -m tse_scraper run --shard 2/3 --node-id Yedek --seed-from C_copy
```

Program yeni bir kayıt klasörü sorar. `C_copy` yazmayın. Başka bir ad verin.

Diğer kişiler kendi numaralarında kalır. Onlara yeni numara vermeyin.

### Herkesi durdurup tek bilgisayarda bitirmek

Sandıkların çoğu inince ve tek hat kalanı yetiştirecek hale gelince herkes kendi penceresinde **bir kez** `Ctrl+C` yapar. Zip’in bitmesini bekleyin. Son satırdaki tam yolu gruba atın.

Zip kesildiyse, program durduktan sonra aynı klasörde şunu çalıştırın. O da bitince tam yolu yazar:

```bat
python -m tse_scraper zip data_r2_shard0of3
```

Her kişiden yalnız o tek zip gelir. Klasörün içindeki dosyaları tek tek göndermeyin.

İşi bitirecek bilgisayarda, proje klasöründe:

```bat
python -m tse_scraper catchup data_r2_shard0of3.zip data_r2_shard1of3.zip data_r2_shard2of3.zip
```

İki grup varsa üçüncü adı silin. Zip adları sizde farklıysa onları yazın. Program her zip’i yanındaki klasöre açar, kayıtlı sandıkları atlar, yalnız eksiği indirir. Yeni dosyalar `data_r2_catchup` klasörüne iner.

Kaç sandık kaldığını indirmenin başında görmek için:

```bat
python -m tse_scraper catchup data_r2_shard0of3.zip data_r2_shard1of3.zip data_r2_shard2of3.zip --prepare-only -y
```

Pencere açık kalır. Dakika özeti bütün hazır sandıkların kayıtlı olduğunu söyleyince bir kez `Ctrl+C` yapın ve zip’in bitmesini bekleyin. TSE sonradan bir sandığı yeniden açarsa program onu da indirir; özet sakinleşene kadar açık bırakın.

### Zip’e bakmadan tek bilgisayarda sürdürmek

Diğer bilgisayarlar durmuş olsun. Zip’leri bu makineye getirmeyin. Bu komut zip açmaz ve zip aramaz. Eski sandıkları yeniden indirmez.

Önce herkes kendi penceresinde **bir kez** `Ctrl+C` yapsın. Zip’in bitmesini beklemeyin. Sonra işi sürdürecek bilgisayarda:

```bat
python -m tse_scraper.tail
```

Klasörü sorar. Enter’a basarsanız `data_r2_tail` kullanılır. Aynı işe sonra yeniden girecekseniz bu klasörü değiştirmeyin.

Komut, **çalıştırdığınız andan 10 dakika öncesinden** başlar ve açık kaldıkça yeni sandıkları indirmeye devam eder. O andan daha eski hazır sandıklar diğer bilgisayarların klasöründe kalır. Sabah birleştirmede o klasörler yine gerekir.

Açılışta şuna benzer bir saat görürsünüz. Soldaki Brezilya saati, parantez içi Türkiye saatidir. İkisi de sizin başlattığınız andan 10 dakika öncedir:

```text
Downloading sections TSE marked ready at or after
  2026-10-25 19:50:00 Brasília (22:50:00 Turkey)
```

`shards` satırı burada `0/1` olur. Gece başındaki `0/3` ile karıştırmayın. Bu komut bütün listeye bakar, numaralara bölmez.

Her dakika eski sandıklar için şuna benzer bir satır gelir. Bu bir hata değildir:

```text
12,400 sections were already ready before 2026-10-25 19:50:00 Brasília (22:50:00 Turkey) and stay with the other machines.
```

Yeni sandık düşünce `Downloaded ...` satırları akar. Pencereyi açık bırakın. TSE sonradan bir sandığı yeniden açarsa ve o saat pencerenin içindeyse onu da indirir.

Durdurmak için bir kez `Ctrl+C` yapın ve zip’in bitmesini bekleyin. Son satır `data_r2_tail.zip` yolunu yazar. Aynı klasörle yeniden açarsanız program aynı başlangıç saatini kullanır. Yeni bir klasör seçerseniz saat yeniden hesaplanır ve arada boşluk kalabilir.

---

## 6. Ertesi sabah

Üç klasörü tek bilgisayarda yan yana koyun. Yoğunluktan sonra tek bilgisayarla devam ettiyseniz `data_r2_catchup` klasörünü de ekleyin. Zip’e bakmadan sürdürdüyseniz onun yerine `data_r2_tail` klasörünü ekleyin. O klasör yalnız son parçayı tutar; numaraların klasörlerini listeden çıkarmayın:

```bat
python -m tse_scraper merge merged.sqlite data_r2_shard0of3 data_r2_shard1of3 data_r2_shard2of3 data_r2_catchup
```

Zip’e bakmadan sürdürdüyseniz son ad `data_r2_tail` olur:

```bat
python -m tse_scraper merge merged.sqlite data_r2_shard0of3 data_r2_shard1of3 data_r2_shard2of3 data_r2_tail
```

Biri yedekten devam ettiyse onun klasörünü de listenin sonuna ekleyin. `merged.sqlite` daha önce varsa komut durur; dosyayı silmeyin, yeni bir ad kullanın.

Klasörlerin kendisini silmeyin. Birleştirme oy tablosunu toplar. İndirilen dosyalar kendi klasörlerinde kalır.
