# Brezilya 2026 Seçim Arşivi

Bu proje, Brezilya’daki 2026 cumhurbaşkanlığı seçiminin sonuçlarını sandık sandık toplayıp saklamak için yazıldı. Amaç bir haber sitesi kurmak değil. Amaç, her sandığın oyunun **ne zaman** geldiğini sonradan inceleyebileceğimiz bir arşiv bırakmak.

Brezilya seçim kurumu TSE, sonuçları herkesin indirebileceği bir sitede yayımlar. Ülkede yaklaşık **516 bin sandık** vardır. Seçim gecesi bu sandıklar yavaş yavaş “hazır” olur. Program o gece boyunca uyanık kalır, yeni gelen sandıkları görür, oy pusulası özetini indirir ve saatiyle birlikte kaydeder.

---

## Program ne yapar?

Program üç işi arka arkaya yapar ve bunu gece boyunca tekrarlar.

1. **Listeyi kontrol eder.** TSE, eyalet eyalet bir durum listesi yayımlar (27 eyalet ve yurt dışı). Program bu listelere kabaca her dakika bakar. Bir sandığın yanında “hazır” saati belirdiyse, o sandığın sonucu gelmiş demektir.

2. **Sandığın fişini alır.** Hazır olan her sandık için kısa bir bilgi dosyası iner. Bu dosyada sandığın kimliği, TSE’nin dosyayı sandıktan aldığı saat ve sonucun parmak izi (dosyanın değişip değişmediğini gösteren bir kod) vardır.

3. **Oyları kaydeder.** Ardından o sandığın oy bültenini indirir. İçinden cumhurbaşkanı adaylarının oylarını, boş ve geçersiz oyları, kayıtlı seçmen sayısını okur ve bir veritabanına yazar. İndirilen dosyanın kendisi de diskte durur.

Kaydedilen saatler araştırmanın asıl malzemesidir:

- TSE sandıktan dosyayı ne zaman aldı
- TSE sandığı “hazır” olarak ne zaman işaretledi
- Bizim program o sandığı ne zaman fark etti
- Dosyayı ne zaman indirdi

Aynı sandık sonradan yeniden gönderilirse (düzeltme, yeniden sayım) eski kayıt silinmez. Yeni hali ayrı bir sürüm olarak saklanır. Böylece “ilk gelen sonuç” ile “sonradan değişen sonuç” birbirine karışmaz.

Program kapatılıp açılırsa kaldığı yerden devam eder. Daha önce inen sandıkları baştan indirmez.

---

## Sharding nedir?

**Sharding**, büyük bir işi önceden belli parçalara bölüp her parçayı ayrı bir bilgisayara vermektir.

Burada bölünen şey eyaletler değil, sandıklardır. Her sandığın sabit bir kimliği vardır (eyalet, belediye, bölge, sandık numarası). Program bu kimlikten her zaman aynı sonucu çıkaran basit bir hesap yapar ve sandığı 0, 1, 2… diye numaralanmış bir gruba koyar.

Üç bilgisayar varsa:

- Birinci makine yalnız 0 numaralı gruptaki sandıkları indirir
- İkinci makine yalnız 1 numaralı grubu
- Üçüncü makine yalnız 2 numaralı grubu

Hesap her makinede aynı olduğu için iki bilgisayar aynı sandığı indirmez ve hiçbir sandık açıkta kalmaz. Gruplar kabaca eşit dağılır; bir eyaletin tamamı tek makineye yığılmaz.

Herkes yine aynı eyalet listelerine bakar, çünkü “yeni sandık geldi mi?” sorusunun cevabı ortak. Ama ağır iş olan indirme, yalnız o makineye düşen sandıklar için yapılır.

Tek makineyle çalışınca sharding kapalıdır: bütün sandıklar aynı bilgisayardadır. Bu, işi üçe bölmenin özel hali gibidir; formül değişmez, sadece parça sayısı 1’dir.

---

## Sharding neden gerekli?

TSE, **tek bir internet adresinden** saniyede kabaca 100 istekten fazlasını kabul etmez. Program nezaket için bunun altında, saniyede yaklaşık 60 istekte kalır. Bu sınır bilgisayarın gücünden gelmez. Aynı adresten daha hızlı gitmek siteyi rahatsız eder ve istekler geri çevrilir.

Bir sandık için en az iki indirme gerekir: fiş ve oy bülteni. Yarım milyon sandık, seçim gecesi **bir milyon civarı indirme** demektir.

Tek adresle, saniyede 60 istekte bu kuyruk birkaç saat sürer. Sonuçlar gece boyunca dalga dalga gelir. Yoğun saatte tek makine yetişemezse sandıklar “yeni geldi” diye işaretlenmiş olur ama biz onları çok sonra indiririz. Araştırmada önemli olan saat farkı bozulur: sandığın gerçekten ne zaman düştüğünü değil, bizim ne zaman yetiştiğimizi kaydetmiş oluruz.

Sharding bu sınırı makine ekleyerek aşar. Her makinenin **kendi internet adresi** vardır, bu yüzden her birinin kendi 60 istek hakkı vardır. Üç makine, kabaca üç kat hız demektir. Her biri TSE’ye karşı yine nazik kalır; hız, kuralları delen tek bir bağlantıdan değil, işin paylaşılmasından gelir.

Bir makinenin kendi kuyruğu boşaldığında o hız çöpe gitmez. Program, kendi grubunun dışında kalan hazır sandıklardan rastgele seçip indirir. Kendi grubu her zaman öndedir. Sabah birleştirmede aynı sandığın en erken görülen kopyası kalır.

Pratikte şu yüzden de gerekir:

- **Gecikme.** Sonuçlar geldikçe indirilir. Kuyruk şişmez, “fark ettik” ile “indirdik” birbirine yakın kalır.
- **Arıza.** Bir makine kapanırsa yalnız onun grubu durur. Diğerleri kendi sandıklarına devam eder. Kapanan makinenin klasörü başka bir bilgisayara kopyalanıp aynı grup oradan sürdürülebilir. Öbür gruplar baştan başlamaz.
- **Ertesi sabah.** Her makinenin kendi veritabanı vardır. İş bitince bu parçalar tek arşivde birleştirilir. Aynı sandık iki yerde varsa en erken kayıt tutulur; düzeltme olarak gelen yeni sürümler saklanır.

Grup sayısı gece boyunca değiştirilmez. Üçe böldüysek sabaha kadar üçtür. Ortada yeni makine eklemek, mevcut bir grubu devralmakla olur; sandıkları yeniden karıştırmakla olmaz. Yoksa dün kimin indirdiği belli olmaz ve işler tekrar eder.

---

## Proje bir bütün olarak

Proje, Brezilya 2026 cumhurbaşkanlığı seçiminin iki turu için düşünüldü. Birinci tur ve ikinci tur ayrı klasörlerde durur; birbirinin üzerine yazılmaz.

Tek başına çalışabilen bir toplayıcıdır. Seçim gecesi birden fazla bilgisayara bölünebilir. Sabah parçalar birleştirilir. Çıktı, her sandık için oylar ve dört saat damgasıdır. Haberlerde görülen “ülke genelinde yüzde kaç” tablosu değildir. O tablolar TSE toplamları yeniledikçe değişir. Bu arşiv ise her sandığın kendi varış hikâyesini tutar: oy nereden, ne zaman, hangi sürümle geldi.

Seçim gecesi beklenen yük kabaca bir milyon indirme ve yaklaşık 10 GB dosyadır. Rahat çalışmak için boşta 30 GB disk yeter.

Kısaca: program sandıkları bekler, geleni indirir, saatini yazar. Sharding, bu işi TSE’nin hız sınırına takılmadan birkaç bilgisayar arasında paylaştırmanın adıdır.
