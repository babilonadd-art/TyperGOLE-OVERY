import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';

const apiBaseUrl = String.fromEnvironment('API_BASE_URL');
const red = Color(0xFFE32636);
const bg = Color(0xFF090909);
const panel = Color(0xFF171717);

const footballFacts = <Map<String, String>>[
  {'category':'MISTRZOSTWA ŚWIATA','title':'Narodziny mundialu','fact':'Pierwsze mistrzostwa świata FIFA rozegrano w 1930 roku w Urugwaju. Gospodarze zostali pierwszymi mistrzami świata.','source':'FIFA · Historia mundialu'},
  {'category':'MISTRZOSTWA ŚWIATA','title':'Pierwszy strzelec','fact':'Pierwszego gola w historii mistrzostw świata zdobył Francuz Lucien Laurent. Trafił w meczu z Meksykiem w 1930 roku.','source':'FIFA · Archiwum mundialu'},
  {'category':'REPREZENTACJE','title':'Pięć gwiazdek Brazylii','fact':'Brazylia jest rekordzistą męskich mistrzostw świata — zdobyła tytuł pięć razy.','source':'FIFA · Mistrzowie świata'},
  {'category':'REPREZENTACJE','title':'Pelé i finał w wieku 17 lat','fact':'Pelé miał 17 lat, gdy zagrał w finale mundialu 1958. W wygranym 5:2 meczu ze Szwecją strzelił dwa gole.','source':'FIFA · Mundial 1958'},
  {'category':'KLUBY','title':'Pięć triumfów z rzędu','fact':'Real Madryt wygrał pięć pierwszych edycji Pucharu Europy — od sezonu 1955/56 do 1959/60.','source':'UEFA · Historia Pucharu Europy'},
  {'category':'HISTORIA','title':'Zasady, które uporządkowały futbol','fact':'W 1863 roku w Anglii powstał The Football Association. Jego pierwsze przepisy pomogły ujednolicić zasady gry.','source':'The FA · Historia federacji'},
  {'category':'NAGRODY','title':'Pierwsza Złota Piłka','fact':'Pierwszą Złotą Piłkę magazynu France Football otrzymał w 1956 roku angielski piłkarz Stanley Matthews.','source':'France Football · Ballon d’Or'},
  {'category':'MISTRZOSTWA ŚWIATA','title':'Meksyk 1970 i trzecia korona','fact':'Brazylia zdobyła trzeci tytuł mistrza świata w 1970 roku. Po tym triumfie otrzymała na własność oryginalne trofeum Jules’a Rimeta.','source':'FIFA · Mundial 1970'},
  {'category':'PIŁKA KOBIECA','title':'Pierwszy mundial kobiet','fact':'Pierwsze oficjalne mistrzostwa świata kobiet FIFA odbyły się w 1991 roku w Chinach. Wygrały je Stany Zjednoczone.','source':'FIFA · Historia mundialu kobiet'},
  {'category':'MISTRZOSTWA ŚWIATA','title':'Anglia na szczycie','fact':'Anglia zdobyła swój jedyny dotąd tytuł mistrza świata mężczyzn w 1966 roku, jako gospodarz turnieju.','source':'FIFA · Mundial 1966'},
];



class ApiSession {
  static const _storage = FlutterSecureStorage();
  static final token = ValueNotifier<String?>(null);
  static Future<void> init() async { token.value = await _storage.read(key: 'session_token'); }
  static Future<Map<String,dynamic>> _post(String path, Map<String,dynamic> data) async {
    final r = await http.post(Uri.parse('${apiBaseUrl.replaceFirst(RegExp(r'/+$'), '')}$path'),
      headers: {'content-type':'application/json'}, body: jsonEncode(data)).timeout(const Duration(seconds:15));
    final decoded = jsonDecode(r.body);
    final result = decoded is Map<String,dynamic> ? decoded : <String,dynamic>{};
    if (r.statusCode < 200 || r.statusCode >= 300) throw Exception(result['error']?.toString() ?? 'Błąd serwera (${r.statusCode})');
    return result;
  }
  static Future<void> _saveAuth(Map<String,dynamic> result) async {
    final value = result['token']?.toString();
    if (value == null || value.isEmpty) throw Exception('Serwer nie zwrócił tokenu logowania.');
    await _storage.write(key:'session_token',value:value);
    token.value = value;
  }
  static Future<void> login(String email,String password) async => _saveAuth(await _post('/auth/login',{'email':email,'password':password}));
  static Future<void> register(String email,String code,String password) async => _saveAuth(await _post('/auth/register',{'email':email,'invite_code':code,'password':password}));
  static Future<Map<String,dynamic>> invite(String email) async {
    final r=await http.post(Uri.parse('${apiBaseUrl.replaceFirst(RegExp(r'/+$'), '')}/admin/invite'),
      headers:{'content-type':'application/json','authorization':'Bearer ${token.value}'},
      body:jsonEncode({'email':email})).timeout(const Duration(seconds:15));
    final d=jsonDecode(r.body) as Map<String,dynamic>;
    if(r.statusCode<200||r.statusCode>=300) throw Exception(d['error']?.toString()??'Nie udało się utworzyć zaproszenia.');
    return d;
  }
  static Future<Map<String,dynamic>> feed() async {
    final r=await http.get(Uri.parse('${apiBaseUrl.replaceFirst(RegExp(r'/+$'), '')}/api/feed'),
      headers:{'authorization':'Bearer ${token.value}'}).timeout(const Duration(seconds:15));
    final d=jsonDecode(r.body);
    if(r.statusCode==401) { await logout(); throw Exception('Sesja wygasła. Zaloguj się ponownie.'); }
    if(r.statusCode<200||r.statusCode>=300) throw Exception(d is Map ? d['error']?.toString()??'Błąd pobierania' : 'Błąd pobierania');
    return Map<String,dynamic>.from(d as Map);
  }
  static Future<void> logout() async {
    await _storage.delete(key:'session_token');
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove('btts_mobile_feed_v1');
    await prefs.remove('btts_mobile_feed_fetched_at');
    await prefs.remove('btts_mobile_feed_attempted_at');
    token.value = null;
  }
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await ApiSession.init();
  runApp(const BttsDubleApp());
}

class BttsDubleApp extends StatelessWidget {
  const BttsDubleApp({super.key});
  @override
  Widget build(BuildContext context) => MaterialApp(
    title: 'BTTS',
    debugShowCheckedModeBanner: false,
    theme: ThemeData(
      brightness: Brightness.dark,
      scaffoldBackgroundColor: bg,
      colorScheme: ColorScheme.fromSeed(seedColor: red, brightness: Brightness.dark),
      appBarTheme: const AppBarTheme(backgroundColor: bg, foregroundColor: Colors.white, elevation: 0),
      navigationBarTheme: NavigationBarThemeData(
        backgroundColor: panel,
        indicatorColor: red.withValues(alpha: .2),
        labelTextStyle: WidgetStateProperty.all(const TextStyle(fontSize: 11, fontWeight: FontWeight.w700)),
      ),
    ),
    home: apiBaseUrl.isEmpty ? const SetupRequired() : const AuthGate(),
  );
}

class SetupRequired extends StatelessWidget {
  const SetupRequired({super.key});
  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: bg,
    body: Center(child: Padding(padding: const EdgeInsets.all(28), child: Column(mainAxisSize: MainAxisSize.min, children: [
      Image.asset('assets/btts_bull_logo.jpg', width: 310, height: 224, fit: BoxFit.contain),
      SizedBox(height: 12),
      Text('BTTS', style: TextStyle(color: red, fontSize: 24, fontWeight: FontWeight.w900)),
      SizedBox(height: 12),
      Text('Prywatny serwer Cloudflare nie został jeszcze skonfigurowany. Aplikacja nie pobiera publicznego pliku z typami.',
        textAlign: TextAlign.center, style: TextStyle(color: Colors.white70)),
    ]))),
  );
}

class AuthGate extends StatelessWidget {
  const AuthGate({super.key});
  @override
  Widget build(BuildContext context) => ValueListenableBuilder<String?>(
    valueListenable: ApiSession.token,
    builder: (context, token, _) => token == null ? const LoginPage() : const Dashboard(),
  );
}

class LoginPage extends StatefulWidget {
  const LoginPage({super.key});
  @override
  State<LoginPage> createState() => _LoginPageState();
}
class _LoginPageState extends State<LoginPage> {
  final email=TextEditingController(), password=TextEditingController();
  bool busy=false;
  String? message;
  Future<void> signIn() async {
    setState((){busy=true;message=null;});
    try { await ApiSession.login(email.text.trim(),password.text); }
    catch(e){if(mounted)setState(()=>message=e.toString().replaceFirst('Exception: ',''));}
    finally{if(mounted)setState(()=>busy=false);}
  }
  Future<void> register() async {
    final e=TextEditingController(text:email.text.trim());
    final code=TextEditingController(), pass=TextEditingController(), confirm=TextEditingController();
    String? err;
    await showDialog<void>(context:context,builder:(ctx)=>StatefulBuilder(builder:(ctx,setDialog)=>AlertDialog(
      backgroundColor:panel,title:const Text('DOŁĄCZ Z KODEM ZAPROSZENIA'),
      content:SingleChildScrollView(child:Column(mainAxisSize:MainAxisSize.min,children:[
        TextField(controller:e,keyboardType:TextInputType.emailAddress,decoration:const InputDecoration(labelText:'E-mail')),
        TextField(controller:code,decoration:const InputDecoration(labelText:'Kod zaproszenia')),
        TextField(controller:pass,obscureText:true,decoration:const InputDecoration(labelText:'Hasło (min. 10 znaków)')),
        TextField(controller:confirm,obscureText:true,decoration:const InputDecoration(labelText:'Powtórz hasło')),
        if(err!=null) Padding(padding:const EdgeInsets.only(top:10),child:Text(err!,style:const TextStyle(color:Colors.orangeAccent))),
      ])),
      actions:[
        TextButton(onPressed:()=>Navigator.pop(ctx),child:const Text('ANULUJ')),
        ElevatedButton(style:ElevatedButton.styleFrom(backgroundColor:red,foregroundColor:Colors.white),onPressed:busy?null:() async {
          if(pass.text.length<10||pass.text!=confirm.text){setDialog(()=>err='Hasło musi mieć min. 10 znaków i oba pola muszą być zgodne.');return;}
          setDialog(()=>busy=true);
          try{await ApiSession.register(e.text.trim(),code.text.trim(),pass.text);if(ctx.mounted)Navigator.pop(ctx);}
          catch(ex){setDialog(()=>err=ex.toString().replaceFirst('Exception: ',''));}
          finally{if(mounted)setState(()=>busy=false);}
        },child:const Text('UTWÓRZ KONTO')),
      ],
    )));
    e.dispose();code.dispose();pass.dispose();confirm.dispose();
  }
  @override
  void dispose(){email.dispose();password.dispose();super.dispose();}
  @override
  Widget build(BuildContext context)=>Scaffold(
    backgroundColor:bg,body:SafeArea(child:Center(child:SingleChildScrollView(padding:const EdgeInsets.all(24),
      child:Column(mainAxisAlignment:MainAxisAlignment.center,children:[
        Image.asset('assets/btts_bull_logo.jpg', width: 310, height: 224, fit: BoxFit.contain),
        const SizedBox(height:8),
        const Text('BTTS',style:TextStyle(color:red,fontSize:26,fontWeight:FontWeight.w900,letterSpacing:1.5)),
        const SizedBox(height:8),
        const Text('Prywatny dostęp tylko na zaproszenie',style:TextStyle(color:Colors.white60)),
        const SizedBox(height:28),
        TextField(controller:email,keyboardType:TextInputType.emailAddress,decoration:const InputDecoration(labelText:'E-mail',filled:true,fillColor:panel,border:OutlineInputBorder())),
        const SizedBox(height:12),
        TextField(controller:password,obscureText:true,decoration:const InputDecoration(labelText:'Hasło',filled:true,fillColor:panel,border:OutlineInputBorder()),onSubmitted:(_)=>busy?null:signIn()),
        if(message!=null)Padding(padding:const EdgeInsets.only(top:12),child:Text(message!,style:const TextStyle(color:Colors.orangeAccent))),
        const SizedBox(height:18),
        SizedBox(width:double.infinity,child:ElevatedButton(onPressed:busy?null:signIn,style:ElevatedButton.styleFrom(backgroundColor:red,foregroundColor:Colors.white,padding:const EdgeInsets.symmetric(vertical:14)),child:Text(busy?'LOGOWANIE…':'ZALOGUJ SIĘ'))),
        TextButton(onPressed:busy?null:register,child:const Text('Mam kod zaproszenia',style:TextStyle(color:Colors.white70))),
      ]),
    ))),
  );
}

class Dashboard extends StatefulWidget {
  const Dashboard({super.key});
  @override
  State<Dashboard> createState() => _DashboardState();
}

class _DashboardState extends State<Dashboard> {
  int tab = 0;
  bool loading = false;
  String? error;
  Map<String, dynamic> feed = {};
  List<Map<String, dynamic>> get singles => (feed['singles'] as List? ?? feed['picks'] as List? ?? []).whereType<Map>().map((e) => Map<String,dynamic>.from(e)).toList();
  String get today => feed['today']?.toString() ?? DateTime.now().toIso8601String().substring(0,10);

  static const _feedCacheKey = 'btts_mobile_feed_v1';
  static const _feedFetchedAtKey = 'btts_mobile_feed_fetched_at';
  static const _feedAttemptedAtKey = 'btts_mobile_feed_attempted_at';
  static const _feedCacheTtl = Duration(minutes: 15);
  static const _minimumManualRefreshGap = Duration(minutes: 15);

  @override
  void initState() { super.initState(); loadCachedThenRefresh(); }

  Future<void> loadCachedThenRefresh() async {
    final prefs = await SharedPreferences.getInstance();
    final cached = prefs.getString(_feedCacheKey);
    if (cached != null) {
      try {
        final decoded = jsonDecode(cached);
        if (decoded is Map<String, dynamic> && mounted) {
          setState(() { feed = decoded; loading = false; error = null; });
        }
      } catch (_) {
        await prefs.remove(_feedCacheKey);
        await prefs.remove(_feedFetchedAtKey);
      }
    }
    final fetchedAt = prefs.getInt(_feedFetchedAtKey);
    final age = fetchedAt == null ? null : DateTime.now().difference(DateTime.fromMillisecondsSinceEpoch(fetchedAt));
    if (age != null && age < _feedCacheTtl) return;
    await refresh(force: false);
  }

  Future<void> inviteFriend() async {
    final controller=TextEditingController();
    final address=await showDialog<String>(context:context,builder:(ctx)=>AlertDialog(
      backgroundColor:panel,title:const Text('ZAPROŚ ZNAJOMEGO'),
      content:TextField(controller:controller,keyboardType:TextInputType.emailAddress,decoration:const InputDecoration(labelText:'Adres e-mail znajomego')),
      actions:[
        TextButton(onPressed:()=>Navigator.pop(ctx),child:const Text('ANULUJ')),
        ElevatedButton(style:ElevatedButton.styleFrom(backgroundColor:red,foregroundColor:Colors.white),onPressed:()=>Navigator.pop(ctx,controller.text.trim()),child:const Text('UTWÓRZ KOD')),
      ],
    ));
    controller.dispose();
    if(address==null||address.isEmpty)return;
    try{
      final result=await ApiSession.invite(address);
      final code=result['invite_code']?.toString()??'';
      if(!mounted)return;
      await showDialog<void>(context:context,builder:(ctx)=>AlertDialog(
        backgroundColor:panel,title:const Text('KOD ZAPROSZENIA GOTOWY'),
        content:SelectableText('E-mail: $address\n\nKod do przekazania znajomemu:\n$code\n\nKod jest jednorazowy i ważny 7 dni. Przekaż go prywatnie. Aplikacja nie wysyła e-maili.'),
        actions:[TextButton(onPressed:()=>Navigator.pop(ctx),child:const Text('ZAMKNIJ'))],
      ));
    }catch(e){if(mounted)ScaffoldMessenger.of(context).showSnackBar(SnackBar(content:Text(e.toString().replaceFirst('Exception: ',''))));}
  }

  Future<void> refresh({bool force = true}) async {
    final prefs = await SharedPreferences.getInstance();
    final nowMs = DateTime.now().millisecondsSinceEpoch;
    final fetchedAt = prefs.getInt(_feedFetchedAtKey);
    if (!force && fetchedAt != null && Duration(milliseconds: nowMs - fetchedAt) < _feedCacheTtl) return;
    final attemptedAt = prefs.getInt(_feedAttemptedAtKey);
    if (!force && attemptedAt != null && Duration(milliseconds: nowMs - attemptedAt) < _minimumManualRefreshGap) return;
    if (!mounted) return;
    await prefs.setInt(_feedAttemptedAtKey, nowMs);
    setState((){loading=true;error=null;});
    try{
      final decoded=await ApiSession.feed();
      await prefs.setString(_feedCacheKey, jsonEncode(decoded));
      await prefs.setInt(_feedFetchedAtKey, DateTime.now().millisecondsSinceEpoch);
      if(!mounted)return;
      setState((){feed=decoded;loading=false;});
    }catch(e){
      if(!mounted)return;
      setState((){
        error = feed.isEmpty ? e.toString().replaceFirst('Exception: ','') : null;
        loading=false;
      });
      if (feed.isNotEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Nie udało się odświeżyć. Wyświetlam ostatnio zapisane typy.')));
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final titles = ['DZISIEJSZE TYPY SOLO', 'ANALIZA MECZÓW', 'HISTORIA SOLO', 'POWIADOMIENIA', 'CIEKAWOSTKI PIŁKARSKIE'];
    return Scaffold(
      appBar: AppBar(
        titleSpacing: 18,
        title: Row(children: [
          Image.asset('assets/btts_bull_logo.jpg', width: 62, height: 45, fit: BoxFit.contain),
          const SizedBox(width: 8),
          Text('BTTS', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: 1.5)),
          SizedBox(width: 5),
          Text('SOLO', style: TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1.5)),
        ]),
        actions: [
          IconButton(onPressed: loading ? null : () => refresh(force: true), icon: const Icon(Icons.refresh, color: red), tooltip: 'Odśwież'),
          IconButton(onPressed: inviteFriend, icon: const Icon(Icons.person_add_alt_1, color: red), tooltip: 'Zaproś znajomego'),
          IconButton(onPressed: ApiSession.logout, icon: const Icon(Icons.logout), tooltip: 'Wyloguj'),
        ],
      ),
      body: SafeArea(child: Column(children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 5, 16, 12),
          child: Container(
            width: double.infinity,
            padding: const EdgeInsets.symmetric(horizontal: 17, vertical: 16),
            decoration: BoxDecoration(
              gradient: const LinearGradient(colors: [Color(0xFF31080D), Color(0xFF111111)]),
              border: Border.all(color: red.withValues(alpha: .6)),
              borderRadius: BorderRadius.circular(17),
            ),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Center(
                child: Image.asset(
                  'assets/btts_bull_logo.jpg',
                  width: 230,
                  height: 166,
                  fit: BoxFit.contain,
                ),
              ),
              const SizedBox(height: 8),
              Text(titles[tab], style: const TextStyle(color: red, fontSize: 11, fontWeight: FontWeight.w900, letterSpacing: 2)),
              const SizedBox(height: 5),
              const Text('BTTS', style: TextStyle(fontSize: 24, fontWeight: FontWeight.w900, letterSpacing: 1)),
              const SizedBox(height: 3),
              Text('Aktualizacja: ${feed['updated_at'] ?? 'oczekuje na dane'}', style: const TextStyle(color: Colors.white60, fontSize: 10)),
            ]),
          ),
        ),
        if (loading) const LinearProgressIndicator(color: red, minHeight: 2),
        Expanded(child: _page()),
      ])),
      bottomNavigationBar: NavigationBar(
        selectedIndex: tab,
        onDestinationSelected: (v) => setState(() => tab = v),
        destinations: const [
          NavigationDestination(icon: Icon(Icons.today_outlined), selectedIcon: Icon(Icons.today), label: 'Dzisiaj'),
          NavigationDestination(icon: Icon(Icons.analytics_outlined), selectedIcon: Icon(Icons.analytics), label: 'Analiza'),
          NavigationDestination(icon: Icon(Icons.history), label: 'Historia'),
          NavigationDestination(icon: Icon(Icons.notifications_none), selectedIcon: Icon(Icons.notifications), label: 'Alerty'),
          NavigationDestination(icon: Icon(Icons.lightbulb_outline), selectedIcon: Icon(Icons.lightbulb), label: 'Ciekawostki'),
        ],
      ),
    );
  }

  Widget _page() {
    if (error != null && feed.isEmpty) return _message(Icons.cloud_off, error!, 'PONÓW PRÓBĘ', refresh);
    if (loading && feed.isEmpty) return const Center(child: CircularProgressIndicator(color: red));
    switch (tab) {
      case 0:
        final todays = singles.where((d) => (d['date'] ?? d['match_date']) == today).toList();
        return _list(todays, empty: 'Na dziś nie ma jeszcze opublikowanych typów SOLO.');
      case 1:
        final todays = singles.where((d) => (d['date'] ?? d['match_date']) == today).toList();
        if (todays.isEmpty) return _message(Icons.query_stats, 'Analizy pojawią się po opublikowaniu typów SOLO.', null, null);
        return ListView(padding: const EdgeInsets.fromLTRB(16, 5, 16, 20), children: [
          for (final d in todays) ...[
            _singleCard(d, analysis: true),
            const SizedBox(height: 12),
          ]
        ]);
      case 2:
        final past = singles.where((d) => ((d['date'] ?? d['match_date'])?.toString() ?? '') .compareTo(today) < 0).toList();
        return _list(past, empty: 'Historia typów SOLO pojawi się tutaj.');
      case 3:
        return _message(Icons.notifications_active_outlined,
          'Powiadomienia push będą kolejnym etapem. Na razie możesz odświeżać aplikację przyciskiem u góry.',
          'ODŚWIEŻ DANE', refresh);
      default:
        return _triviaPage();
    }
  }

  Widget _triviaPage() {
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 5, 16, 24),
      children: [
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            gradient: const LinearGradient(colors: [Color(0xFF31080D), Color(0xFF171717)]),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: red.withValues(alpha: .55)),
          ),
          child: const Row(children: [
            Icon(Icons.lightbulb, color: red, size: 30),
            SizedBox(width: 12),
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('PIŁKARSKA WIEDZA', style: TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1.2)),
              SizedBox(height: 4),
              Text('Krótkie fakty, wielkie historie i rekordy futbolu.', style: TextStyle(color: Colors.white70, fontSize: 12)),
            ])),
          ]),
        ),
        const SizedBox(height: 14),
        for (var i = 0; i < footballFacts.length; i++) ...[
          Container(
            padding: const EdgeInsets.all(15),
            decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(15), border: Border.all(color: Colors.white12)),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 5),
                  decoration: BoxDecoration(color: red.withValues(alpha: .15), borderRadius: BorderRadius.circular(7)),
                  child: Text(footballFacts[i]['category']!, style: const TextStyle(color: red, fontSize: 9, fontWeight: FontWeight.w900, letterSpacing: .7)),
                ),
                const Spacer(),
                Text('#${i + 1}', style: const TextStyle(color: Colors.white38, fontSize: 11, fontWeight: FontWeight.bold)),
              ]),
              const SizedBox(height: 10),
              Text(footballFacts[i]['title']!, style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w900)),
              const SizedBox(height: 7),
              Text(footballFacts[i]['fact']!, style: const TextStyle(color: Colors.white70, height: 1.45, fontSize: 13)),
              const SizedBox(height: 10),
              Text('ŹRÓDŁO: ${footballFacts[i]['source']!}', style: const TextStyle(color: Colors.white38, fontSize: 9, fontWeight: FontWeight.w700)),
            ]),
          ),
          const SizedBox(height: 11),
        ],
      ],
    );
  }

  Widget _list(List<Map<String,dynamic>> items, {required String empty}) {
    if (items.isEmpty) return _message(Icons.sports_soccer, empty, 'ODŚWIEŻ', refresh);
    return RefreshIndicator(
      color: red,
      onRefresh: refresh,
      child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 22), children: [
        for (final d in items) ...[_singleCard(d), const SizedBox(height: 12)]
      ]),
    );
  }

  Widget _singleCard(Map<String,dynamic> p, {bool analysis = false}) {
    final resultStatus = (p['result_status'] ?? '').toString();
    final settled = p['settled'] == true || resultStatus == 'won' || resultStatus == 'lost';
    final won = p['won'] is bool ? p['won'] as bool : resultStatus == 'won' ? true : resultStatus == 'lost' ? false : null;
    final status = !settled ? 'OCZEKUJE' : won == true ? 'WYGRANY' : won == false ? 'PRZEGRANY' : (p['result_label'] ?? 'ROZLICZONY').toString();
    final statusColor = !settled ? Colors.orangeAccent : won == true ? Colors.greenAccent : won == false ? red : Colors.white70;
    final date = (p['date'] ?? p['match_date'] ?? '').toString();
    return Container(
      padding: const EdgeInsets.all(15),
      decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(16), border: Border.all(color: Colors.white12)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Text('SOLO #${p['number'] ?? '?'}', style: const TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1)),
          const Spacer(),
          Text(status, style: TextStyle(fontSize: 10, fontWeight: FontWeight.w900, color: statusColor)),
        ]),
        if (date.isNotEmpty) ...[
          const SizedBox(height: 5),
          Text('DATA MECZU: $date', style: const TextStyle(color: Colors.white54, fontSize: 10)),
        ],
        const SizedBox(height: 12),
        _leg(p, analysis: analysis),
        const Divider(height: 24, color: Colors.white12),
        Row(children: [
          const Text('KURS BTTS FT', style: TextStyle(color: Colors.white60, fontSize: 10, fontWeight: FontWeight.bold)),
          const Spacer(),
          Text(p['odds']?.toString() ?? '—', style: const TextStyle(color: red, fontSize: 22, fontWeight: FontWeight.w900)),
        ]),
        if (settled && (p['score'] ?? p['settled_score']) != null && (p['score'] ?? p['settled_score']).toString().isNotEmpty)
          Padding(padding: const EdgeInsets.only(top: 5), child: Text('WYNIK: ${p['score'] ?? p['settled_score']}', style: const TextStyle(color: Colors.white70, fontWeight: FontWeight.bold))),
      ]),
    );
  }

  Widget _leg(Map<String,dynamic> p, {bool analysis = false}) {
    final kickoffRaw = (p['kickoff_time'] ?? p['kickoff'] ?? '').toString();
    final kickoff = DateTime.tryParse(kickoffRaw)?.toLocal();
    final time = kickoff != null
        ? '${kickoff.hour.toString().padLeft(2,'0')}:${kickoff.minute.toString().padLeft(2,'0')}'
        : RegExp(r'^\\d{1,2}:\\d{2}$').hasMatch(kickoffRaw) ? kickoffRaw : 'Godzina nieznana';
    final a = Map<String,dynamic>.from(p['analysis'] as Map? ?? {});
    final metrics = Map<String,dynamic>.from(a['metrics'] as Map? ?? {});
    final score = a['score'];
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(p['league']?.toString().isNotEmpty == true ? p['league'].toString() : 'Liga niepodana',
        style: const TextStyle(color: Colors.white70, fontSize: 11, fontWeight: FontWeight.w700)),
      const SizedBox(height: 4),
      Text('$time  ·  ${p['home'] ?? '—'} vs ${p['away'] ?? '—'}',
        style: const TextStyle(fontSize: 14, fontWeight: FontWeight.w800)),
      const SizedBox(height: 6),
      Row(children: [
        Text('BTTS FT  ·  kurs ${p['odds'] ?? '—'}', style: const TextStyle(color: Colors.white60, fontSize: 11)),
        const Spacer(),
        if (p['settled'] == true) Text(p['score']?.toString() ?? 'ROZLICZONY', style: const TextStyle(color: Colors.greenAccent, fontWeight: FontWeight.bold)),
        if (p['bet_url']?.toString().startsWith('https://') == true)
          TextButton(onPressed: () => launchUrl(Uri.parse(p['bet_url']), mode: LaunchMode.externalApplication), child: const Text('Kurs', style: TextStyle(color: red))),
      ]),
      if (analysis) ...[
        const SizedBox(height: 7),
        Text('Ocena modelu: ${score ?? 'brak'}  ·  Metoda: ${a['method'] ?? '—'}',
          style: const TextStyle(color: Colors.white70, fontSize: 11)),
        const SizedBox(height: 3),
        Text('Próba: dom ${(a['samples'] as Map?)?['home'] ?? 0}, wyjazd ${(a['samples'] as Map?)?['away'] ?? 0}',
          style: const TextStyle(color: Colors.white54, fontSize: 10)),
        if (metrics['model_probability'] != null)
          Text('Prawdopodobieństwo modelu: ${(100 * (metrics['model_probability'] as num)).toStringAsFixed(1)}%',
            style: const TextStyle(color: Colors.white70, fontSize: 11)),
      ],
    ]);
  }

  Widget _message(IconData icon, String message, String? action, VoidCallback? callback) => Center(
    child: Padding(padding: const EdgeInsets.all(28), child: Column(mainAxisSize: MainAxisSize.min, children: [
      Icon(icon, size: 42, color: red),
      const SizedBox(height: 14),
      Text(message, textAlign: TextAlign.center, style: const TextStyle(color: Colors.white70, height: 1.5)),
      if (action != null && callback != null) ...[
        const SizedBox(height: 14),
        ElevatedButton(onPressed: callback, style: ElevatedButton.styleFrom(backgroundColor: red, foregroundColor: Colors.white), child: Text(action)),
      ],
    ])),
  );
}
