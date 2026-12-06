import 'dart:async';
import 'dart:convert';
import 'dart:io' show HttpDate, WebSocket;
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';

const apiBaseUrl = String.fromEnvironment('API_BASE_URL');
const red = Color(0xFFE32636);
const bg = Color(0xFF090909);
const panel = Color(0xFF171717);

class BttsNotifications {
  static final plugin = FlutterLocalNotificationsPlugin();
  static Future<void> init() async {
    const settings = InitializationSettings(android: AndroidInitializationSettings('@mipmap/ic_launcher'));
    await plugin.initialize(settings);
    await plugin.resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>()?.requestNotificationsPermission();
  }
  static Future<bool> enabled(String key) async => (await SharedPreferences.getInstance()).getBool(key) ?? true;
  static Future<void> setEnabled(String key,bool value) async => (await SharedPreferences.getInstance()).setBool(key,value);
  static String id(Map<String,dynamic> p)=>(p['id'] ?? '${p['date'] ?? p['match_date'] ?? ''}|${p['home'] ?? ''}|${p['away'] ?? ''}').toString();
  static String status(Map<String,dynamic> p) {
    final s=(p['result_status']??'').toString().toLowerCase();
    if(p['settled']==true || s=='won' || s=='lost') return s=='won' || p['won']==true ? 'won':'lost';
    return 'pending';
  }
  static Future<void> inspect(List<Map<String,dynamic>> picks) async {
    final prefs=await SharedPreferences.getInstance();
    final oldRaw=prefs.getString('btts_alert_snapshot_v1');
    Map<String,dynamic> old={};
    if(oldRaw!=null){try{old=Map<String,dynamic>.from(jsonDecode(oldRaw) as Map);}catch(_){}}
    final current=<String,dynamic>{};
    for(final p in picks){
      final key=id(p), now=status(p), before=old[key]?.toString()??'';
      current[key]=now;
      final teams='${p['home']??'Gospodarze'} vs ${p['away']??'Goście'}';
      if(before.isEmpty && oldRaw!=null && await enabled('btts_alert_new_pick')) {
        await show(teams,'Nowy typ BTTS SOLO',100000+key.hashCode.abs()%900000);
      } else if(before=='pending' && (now=='won'||now=='lost') && await enabled('btts_alert_settled')) {
        await show(teams,now=='won'?'Typ rozliczony: WYGRANY':'Typ rozliczony: PRZEGRANY',200000+key.hashCode.abs()%900000);
      }
    }
    await prefs.setString('btts_alert_snapshot_v1',jsonEncode(current));
  }
  static Future<void> show(String body,String title,int id) async {
    const details=NotificationDetails(android:AndroidNotificationDetails('btts_alerts','Alerty BTTS',
      channelDescription:'Nowe typy i rozliczenia BTTS',importance:Importance.high,priority:Priority.high));
    await plugin.show(id,title,body,details);
  }
}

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
  static Future<Map<String,dynamic>> chatMessages() async {
    final r=await http.get(Uri.parse('${apiBaseUrl.replaceFirst(RegExp(r'/+$'), '')}/api/chat'),
      headers:{'authorization':'Bearer ${token.value}'}).timeout(const Duration(seconds:12));
    final d=jsonDecode(r.body);
    if(r.statusCode==401){await logout();throw Exception('Sesja wygasła. Zaloguj się ponownie.');}
    if(r.statusCode<200||r.statusCode>=300)throw Exception(d is Map?d['error']?.toString()??'Błąd czatu':'Błąd czatu');
    return Map<String,dynamic>.from(d as Map);
  }
  static Future<WebSocket> chatLive() async {
    final base=Uri.parse(apiBaseUrl.replaceFirst(RegExp(r'/+$'), '')+'/api/chat/live');
    final socketUri=base.replace(scheme:base.scheme=='https'?'wss':'ws');
    return WebSocket.connect(socketUri.toString(),
      headers:{'authorization':'Bearer ${token.value}'}).timeout(const Duration(seconds:12));
  }
  static Future<void> chatSend(String nickname,String message) async {
    final r=await http.post(Uri.parse('${apiBaseUrl.replaceFirst(RegExp(r'/+$'), '')}/api/chat'),
      headers:{'content-type':'application/json','authorization':'Bearer ${token.value}'},
      body:jsonEncode({'nickname':nickname,'message':message})).timeout(const Duration(seconds:12));
    final d=jsonDecode(r.body);
    if(r.statusCode==401){await logout();throw Exception('Sesja wygasła. Zaloguj się ponownie.');}
    if(r.statusCode<200||r.statusCode>=300)throw Exception(d is Map?d['error']?.toString()??'Nie udało się wysłać wiadomości.':'Nie udało się wysłać wiadomości.');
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
  await BttsNotifications.init();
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
        // The bull artwork already carries the BTTS branding; do not repeat it below.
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

class SharedChatPage extends StatefulWidget {
  const SharedChatPage({super.key});
  @override
  State<SharedChatPage> createState() => _SharedChatPageState();
}

class _SharedChatPageState extends State<SharedChatPage> with WidgetsBindingObserver {
  final input=TextEditingController();
  final scroll=ScrollController();
  Timer? reconnectTimer;
  WebSocket? liveSocket;
  int reconnectAttempt=0;
  List<Map<String,dynamic>> messages=[];
  String nickname='';
  String? error;
  int activeUsers=0;
  bool loading=true, sending=false;

  @override
  void initState(){super.initState();WidgetsBinding.instance.addObserver(this);_start();}

  @override
  void didChangeAppLifecycleState(AppLifecycleState state){
    if(state==AppLifecycleState.resumed){
      _connectLive();
    }else{
      reconnectTimer?.cancel();
      final current=liveSocket;
      liveSocket=null;
      current?.close();
    }
  }
  Future<void> _start() async {
    final prefs=await SharedPreferences.getInstance();
    nickname=prefs.getString('btts_chat_nickname')??'';
    if(nickname.isEmpty && mounted){
      final c=TextEditingController();
      final chosen=await showDialog<String>(context:context,barrierDismissible:false,builder:(ctx)=>AlertDialog(
        backgroundColor:panel,title:const Text('USTAW NICK DO CZATU'),
        content:TextField(controller:c,maxLength:24,decoration:const InputDecoration(hintText:'Np. FanBTTS')),
        actions:[ElevatedButton(style:ElevatedButton.styleFrom(backgroundColor:red,foregroundColor:Colors.white),
          onPressed:()=>Navigator.pop(ctx,c.text.trim()),child:const Text('ZAPISZ NICK'))],
      ));
      c.dispose();
      if(chosen==null||chosen.trim().length<2){
        if(mounted) setState(()=>error='Wpisz nick składający się z co najmniej 2 znaków.');
        return;
      }
      nickname=chosen.trim();
      await prefs.setString('btts_chat_nickname',nickname);
    }
    await _load();
    _connectLive();
  }

  Future<void> _load() async {
    try{
      final data=await ApiSession.chatMessages();
      if(!mounted)return;
      final rows=(data['messages'] as List? ?? []).whereType<Map>().map((e)=>Map<String,dynamic>.from(e)).toList();
      setState(() { messages=rows; activeUsers=(data['active_users'] as num?)?.toInt()??0; error=null; loading=false; });
    }catch(e){
      if(mounted)setState(() { error=e.toString().replaceFirst('Exception: ',''); loading=false; });
    }
  }

  void _scheduleReconnect(){
    if(!mounted||reconnectTimer?.isActive==true)return;
    const delays=[2,4,8,15,30];
    final delay=delays[reconnectAttempt<delays.length?reconnectAttempt:delays.length-1];
    reconnectAttempt++;
    reconnectTimer=Timer(Duration(seconds:delay),_connectLive);
  }

  Future<void> _connectLive() async {
    if(!mounted||liveSocket!=null)return;
    reconnectTimer?.cancel();
    try{
      final connection=await ApiSession.chatLive();
      if(!mounted){connection.close();return;}
      liveSocket=connection;
      reconnectAttempt=0;
      connection.listen((event){
        try{
          final decoded=jsonDecode(event.toString());
          if(decoded is! Map)return;
          final type=decoded['type']?.toString();
          if(type=='presence'){
            final count=(decoded['active_users'] as num?)?.toInt()??0;
            if(mounted)setState(()=>activeUsers=count);
          }else if(type=='message' && decoded['message'] is Map){
            final message=Map<String,dynamic>.from(decoded['message'] as Map);
            final id=message['id'];
            if(!messages.any((item)=>item['id']==id)){
              final nearBottom=!scroll.hasClients||scroll.position.maxScrollExtent-scroll.position.pixels<120;
              if(mounted)setState(()=>messages=[...messages,message]);
              if(nearBottom)WidgetsBinding.instance.addPostFrameCallback((_){
                if(mounted&&scroll.hasClients)scroll.animateTo(scroll.position.maxScrollExtent,
                  duration:const Duration(milliseconds:180),curve:Curves.easeOut);
              });
            }
          }
        }catch(_){}
      },onError:(_){
        if(identical(liveSocket,connection))liveSocket=null;
        _scheduleReconnect();
      },onDone:(){
        if(identical(liveSocket,connection)){
          liveSocket=null;
          _scheduleReconnect();
        }
      },cancelOnError:true);
    }catch(_){
      _scheduleReconnect();
    }
  }

  Future<void> _send() async {
    final value=input.text.trim();
    if(value.isEmpty||sending)return;
    setState(()=>sending=true);
    try{
      await ApiSession.chatSend(nickname,value);
      input.clear();
    }catch(e){
      if(mounted)ScaffoldMessenger.of(context).showSnackBar(SnackBar(content:Text(e.toString().replaceFirst('Exception: ',''))));
    }finally{if(mounted)setState(()=>sending=false);}
  }

  @override
  void dispose(){
    WidgetsBinding.instance.removeObserver(this);
    reconnectTimer?.cancel();
    liveSocket?.close();
    input.dispose();scroll.dispose();super.dispose();
  }

  @override
  Widget build(BuildContext context)=>Column(children:[
    Padding(padding:const EdgeInsets.fromLTRB(16,0,16,10),child:Container(
      padding:const EdgeInsets.all(12),
      decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(13),border:Border.all(color:red.withValues(alpha:.35))),
      child:Row(children:[
        const Icon(Icons.groups,color:red),const SizedBox(width:8),
        const Expanded(child:Text('WSPÓLNY CZAT BTTS',style:TextStyle(fontWeight:FontWeight.w900))),
        Container(width:7,height:7,decoration:const BoxDecoration(color:Colors.greenAccent,shape:BoxShape.circle)),
        const SizedBox(width:5),Text('$activeUsers aktywnych',style:const TextStyle(color:Colors.white60,fontSize:11)),
      ]))),
    if(error!=null)Padding(padding:const EdgeInsets.symmetric(horizontal:16,vertical:4),child:Text(error!,style:const TextStyle(color:Colors.orangeAccent,fontSize:12))),
    Expanded(child:loading&&messages.isEmpty
      ? const Center(child:CircularProgressIndicator(color:red))
      : messages.isEmpty
        ? const Center(child:Text('Jeszcze cisza na czacie. Napisz pierwszy! ⚽',style:TextStyle(color:Colors.white60)))
        : ListView.builder(controller:scroll,padding:const EdgeInsets.fromLTRB(14,4,14,12),itemCount:messages.length,
          itemBuilder:(ctx,i){
            final m=messages[i];
            final dt=DateTime.tryParse(m['created_at']?.toString()??'')?.toLocal();
            final stamp=dt==null?'':dt.hour.toString().padLeft(2,'0')+':'+dt.minute.toString().padLeft(2,'0');
            return Container(margin:const EdgeInsets.only(bottom:9),padding:const EdgeInsets.all(12),
              decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(13),border:Border.all(color:Colors.white10)),
              child:Column(crossAxisAlignment:CrossAxisAlignment.start,children:[
                Row(children:[Expanded(child:Text(m['nickname']?.toString()??'Użytkownik',style:const TextStyle(color:red,fontWeight:FontWeight.w900))),
                  Text(stamp,style:const TextStyle(color:Colors.white38,fontSize:10))]),
                const SizedBox(height:5),Text(m['message']?.toString()??'',style:const TextStyle(fontSize:14,height:1.3)),
              ]));
          })),
    SafeArea(top:false,child:Padding(padding:const EdgeInsets.fromLTRB(12,7,12,8),child:Row(children:[
      Expanded(child:TextField(controller:input,maxLength:500,minLines:1,maxLines:4,textCapitalization:TextCapitalization.sentences,
        decoration:InputDecoration(counterText:'',hintText:'Napisz wiadomość...',filled:true,fillColor:panel,
          border:OutlineInputBorder(borderRadius:BorderRadius.circular(14),borderSide:BorderSide.none),
          contentPadding:const EdgeInsets.symmetric(horizontal:14,vertical:12)),
        onSubmitted:(_)=>_send())),
      const SizedBox(width:8),
      IconButton.filled(onPressed:sending?null:_send,style:IconButton.styleFrom(backgroundColor:red),
        icon:sending?const SizedBox(width:18,height:18,child:CircularProgressIndicator(strokeWidth:2,color:Colors.white)):const Icon(Icons.send)),
    ]))),
  ]);
}

class Dashboard extends StatefulWidget {
  const Dashboard({super.key});
  @override
  State<Dashboard> createState() => _DashboardState();
}


class AlertSettingsPage extends StatefulWidget {
  const AlertSettingsPage({super.key});
  @override
  State<AlertSettingsPage> createState()=>_AlertSettingsPageState();
}
class _AlertSettingsPageState extends State<AlertSettingsPage> {
  bool newPick=true, settled=true, ready=false;
  @override
  void initState(){super.initState();_load();}
  Future<void> _load() async {
    newPick=await BttsNotifications.enabled('btts_alert_new_pick');
    settled=await BttsNotifications.enabled('btts_alert_settled');
    if(mounted)setState(()=>ready=true);
  }
  Widget _item(IconData icon,String title,String desc,bool value,ValueChanged<bool> change)=>Container(
    margin:const EdgeInsets.only(bottom:12),padding:const EdgeInsets.all(14),
    decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(14),border:Border.all(color:Colors.white12)),
    child:Row(children:[
      Icon(icon,color:red,size:26),const SizedBox(width:12),
      Expanded(child:Column(crossAxisAlignment:CrossAxisAlignment.start,children:[
        Text(title,style:const TextStyle(fontWeight:FontWeight.w900)),
        const SizedBox(height:4),Text(desc,style:const TextStyle(color:Colors.white60,fontSize:11)),
      ])),
      Switch(value:value,activeColor:red,onChanged:change),
    ]));
  @override
  Widget build(BuildContext context)=>!ready?const Center(child:CircularProgressIndicator(color:red)):ListView(
    padding:const EdgeInsets.all(16),children:[
      _item(Icons.add_alert,'Nowy typ','Powiadomienie, gdy pojawi się nowy typ BTTS SOLO.',newPick,(v) async {
        await BttsNotifications.setEnabled('btts_alert_new_pick',v);setState(()=>newPick=v);
      }),
      _item(Icons.task_alt,'Rozliczenie typu','Powiadomienie, gdy typ zostanie rozliczony jako wygrany lub przegrany.',settled,(v) async {
        await BttsNotifications.setEnabled('btts_alert_settled',v);setState(()=>settled=v);
      }),
      const SizedBox(height:8),
      const Text('Aplikacja sprawdza aktualizacje co 2 minuty, gdy jest otwarta. Powiadomienia po zamknięciu aplikacji wymagają dodatkowej konfiguracji usługi push. Zezwól też na alerty BTTS w ustawieniach Androida.',style:TextStyle(color:Colors.white54,fontSize:11,height:1.5)),
    ]);
}

class _DashboardState extends State<Dashboard> {
  int tab = 0;
  Timer? alertPoller;
  bool loading = false;
  String? error;
  Map<String, dynamic> feed = {};
  List<Map<String, String>> footballNews = [];
  bool newsLoading = false;
  String? newsError;
  DateTime? newsUpdatedAt;
  List<Map<String, dynamic>> get singles => (feed['singles'] as List? ?? feed['picks'] as List? ?? []).whereType<Map>().map((e) => Map<String,dynamic>.from(e)).toList();
  String get today => feed['today']?.toString() ?? DateTime.now().toIso8601String().substring(0,10);

  static const _feedCacheKey = 'btts_mobile_feed_v1';
  static const _feedFetchedAtKey = 'btts_mobile_feed_fetched_at';
  static const _feedAttemptedAtKey = 'btts_mobile_feed_attempted_at';
  static const _feedCacheTtl = Duration(minutes: 15);
  static const _minimumManualRefreshGap = Duration(minutes: 15);

  @override
  void initState() {
    super.initState();
    loadCachedThenRefresh();
    alertPoller=Timer.periodic(const Duration(minutes:2),(_) {
      if(mounted && ApiSession.token.value!=null && !loading) refresh(force:true);
    });
  }
  @override
  void dispose(){alertPoller?.cancel();super.dispose();}

  String _xmlText(String input) {
    var value = input.replaceAll(RegExp(r'<!\[CDATA\[(.*?)\]\]>', dotAll: true), r'$1');
    value = value.replaceAll(RegExp(r'<[^>]+>'), ' ');
    value = value
      .replaceAll('&amp;', '&').replaceAll('&quot;', '"')
      .replaceAll('&#39;', "'").replaceAll('&apos;', "'")
      .replaceAll('&lt;', '<').replaceAll('&gt;', '>');
    value = value.replaceAllMapped(RegExp(r'&#(\d+);'), (m) => String.fromCharCode(int.parse(m[1]!)));
    value = value.replaceAllMapped(RegExp(r'&#x([0-9a-fA-F]+);'), (m) => String.fromCharCode(int.parse(m[1]!, radix: 16)));
    return value.replaceAll(RegExp(r'\s+'), ' ').trim();
  }

  String _rssTag(String item, String tag) {
    final match = RegExp('<$tag(?:\\s[^>]*)?>([\\s\\S]*?)</$tag>', caseSensitive: false).firstMatch(item);
    return match == null ? '' : _xmlText(match.group(1)!);
  }

  DateTime? _rssDate(String value) {
    try { return HttpDate.parse(value); } catch (_) { return DateTime.tryParse(value); }
  }


  String _rssImageUrl(String item) {
    final patterns = [
      RegExp(r'<media:thumbnail[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<media:content[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<enclosure[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<img[^>]+src="([^"]+)"', caseSensitive: false),
    ];
    for (final pattern in patterns) {
      final match = pattern.firstMatch(item);
      final value = match?.group(1)?.trim() ?? '';
      final uri = Uri.tryParse(value);
      if (uri != null && uri.scheme == 'https' && uri.host.isNotEmpty) return value;
    }
    return '';
  }

  bool _isTodayWarsaw(DateTime? date) {
    if (date == null) return false;
    final local = date.toLocal();
    final now = DateTime.now();
    return local.year == now.year && local.month == now.month && local.day == now.day;
  }

  Future<void> loadFootballNews() async {
    if (newsLoading) return;
    setState(() { newsLoading = true; newsError = null; });
    const urls = [
      'https://news.google.com/rss/search?q=pi%C5%82ka%20no%C5%BCna%20ciekawostki%20OR%20rekordy%20futbol&hl=pl&gl=PL&ceid=PL:pl',
      'https://news.google.com/rss/search?q=pi%C5%82ka%20no%C5%BCna%20najnowsze&hl=pl&gl=PL&ceid=PL:pl',
    ];
    try {
      final responses = await Future.wait(urls.map((url) => http.get(
        Uri.parse(url),
        headers: {'User-Agent': 'BTTS-Android/1.0'},
      ).timeout(const Duration(seconds: 18)).catchError((_) => http.Response('', 503))));
      final found = <Map<String, String>>[];
      for (final response in responses) {
        if (response.statusCode < 200 || response.statusCode >= 300) continue;
        final xml = response.body;
        for (final match in RegExp(r'<item>([\s\S]*?)</item>', caseSensitive: false).allMatches(xml)) {
          final item = match.group(1)!;
          final title = _rssTag(item, 'title');
          final link = _rssTag(item, 'link');
          if (title.isEmpty || link.isEmpty || found.any((x) => x['link'] == link)) continue;
          final source = _rssTag(item, 'source');
          final description = _rssTag(item, 'description');
          final published = _rssTag(item, 'pubDate');
          final publishedAt = _rssDate(published);
          // Show only articles published today in the phone's local (Polish) date.
          if (!_isTodayWarsaw(publishedAt)) continue;
          found.add({
            'title': title,
            'description': description,
            'link': link,
            'image': _rssImageUrl(item),
            'source': source.isEmpty ? 'Google News · wiadomości piłkarskie' : source,
            'published': published,
          });
        }
      }
      found.sort((a, b) {
        final da = _rssDate(a['published'] ?? '') ?? DateTime.fromMillisecondsSinceEpoch(0);
        final db = _rssDate(b['published'] ?? '') ?? DateTime.fromMillisecondsSinceEpoch(0);
        return db.compareTo(da);
      });
      if (!mounted) return;
      setState(() {
        footballNews = found.take(30).toList();
        newsUpdatedAt = DateTime.now();
        newsError = footballNews.isEmpty ? 'Nie udało się pobrać świeżych materiałów. Spróbuj ponownie za chwilę.' : null;
        newsLoading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() { newsError = 'Brak połączenia z serwisem wiadomości. Sprawdź internet i spróbuj ponownie.'; newsLoading = false; });
    }
  }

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
      await BttsNotifications.inspect(singles);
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
    final titles = ['DZISIEJSZE TYPY SOLO', 'ANALIZA MECZÓW', 'CENTRUM WYNIKÓW', 'STATYSTYKI', 'CIEKAWOSTKI PIŁKARSKIE', 'CZAT SPOŁECZNOŚCI BTTS', 'ALERTY BTTS'];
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
          IconButton(onPressed: ()=>setState(()=>tab=6), icon: const Icon(Icons.notifications_active_outlined,color:red), tooltip:'Alerty'),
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
            child: Row(children: [
              Container(
                width: 48, height: 48,
                decoration: BoxDecoration(color: red.withValues(alpha: .14), borderRadius: BorderRadius.circular(14)),
                child: Icon(
                  [Icons.today, Icons.analytics_outlined, Icons.sports_score, Icons.query_stats, Icons.lightbulb_outline, Icons.forum_outlined, Icons.notifications_active_outlined][tab],
                  color: red, size: 25,
                ),
              ),
              const SizedBox(width: 13),
              Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(titles[tab], style: const TextStyle(color: red, fontSize: 11, fontWeight: FontWeight.w900, letterSpacing: 1.2)),
                const SizedBox(height: 5),
                Text(
                  tab == 0 ? 'Dzisiejsze typy BTTS FT' :
                  tab == 1 ? 'Szczegóły i ocena modelu' :
                  tab == 2 ? 'Rezultaty i rozliczenia' :
                  tab == 3 ? 'Skuteczność i bilans' :
                  tab == 4 ? 'Świeże wiadomości z futbolu' : tab == 5 ? 'Wspólna rozmowa społeczności' : 'Powiadomienia o typach i wynikach',
                  style: const TextStyle(color: Colors.white70, fontSize: 11),
                ),
                const SizedBox(height: 4),
                Text('Aktualizacja: ${feed['updated_at'] ?? 'oczekuje na dane'}', style: const TextStyle(color: Colors.white38, fontSize: 9)),
              ])),
            ]),
          ),
        ),
        if (loading) const LinearProgressIndicator(color: red, minHeight: 2),
        Expanded(child: _page()),
      ])),
      bottomNavigationBar: NavigationBar(
        selectedIndex: tab,
        onDestinationSelected: (v) { setState(() => tab = v); if (v == 4) loadFootballNews(); },
        destinations: const [
          NavigationDestination(icon: Icon(Icons.today_outlined), selectedIcon: Icon(Icons.today), label: 'Dzisiaj'),
          NavigationDestination(icon: Icon(Icons.analytics_outlined), selectedIcon: Icon(Icons.analytics), label: 'Analiza'),
          NavigationDestination(icon: Icon(Icons.sports_score_outlined), selectedIcon: Icon(Icons.sports_score), label: 'Wyniki'),
          NavigationDestination(icon: Icon(Icons.query_stats_outlined), selectedIcon: Icon(Icons.query_stats), label: 'Statystyki'),
          NavigationDestination(icon: Icon(Icons.lightbulb_outline), selectedIcon: Icon(Icons.lightbulb), label: 'Wieści'),
          NavigationDestination(icon: Icon(Icons.forum_outlined), selectedIcon: Icon(Icons.forum), label: 'Czat'),
          NavigationDestination(icon: Icon(Icons.notifications_none), selectedIcon: Icon(Icons.notifications_active), label: 'Alerty'),
        ],
      ),
    );
  }

  List<Map<String,dynamic>> _numberForDisplay(List<Map<String,dynamic>> items, {bool newestFirst = false}) {
    // Preserve the number assigned when the pick was published.
    // Settlement status must never affect numbering or card order.
    final numbered = <Map<String,dynamic>>[];
    final fallbackCounters = <String,int>{};
    for (final original in items) {
      final item = Map<String,dynamic>.from(original);
      final date = (item['date'] ?? item['match_date'] ?? '').toString();
      final rawNumber = item['number'];
      final existingNumber = rawNumber is num
          ? rawNumber.toInt()
          : int.tryParse(rawNumber?.toString() ?? '');
      if (existingNumber != null && existingNumber > 0) {
        item['number'] = existingNumber;
      } else {
        final next = (fallbackCounters[date] ?? 0) + 1;
        fallbackCounters[date] = next;
        item['number'] = next;
      }
      numbered.add(item);
    }
    numbered.sort((a, b) {
      final dateA = (a['date'] ?? a['match_date'] ?? '').toString();
      final dateB = (b['date'] ?? b['match_date'] ?? '').toString();
      final dateOrder = newestFirst ? dateB.compareTo(dateA) : dateA.compareTo(dateB);
      if (dateOrder != 0) return dateOrder;
      final numberA = (a['number'] as num).toInt();
      final numberB = (b['number'] as num).toInt();
      return numberA.compareTo(numberB);
    });
    return numbered;
  }

  Widget _page() {
    if (error != null && feed.isEmpty) return _message(Icons.cloud_off, error!, 'PONÓW PRÓBĘ', refresh);
    if (loading && feed.isEmpty) return const Center(child: CircularProgressIndicator(color: red));
    switch (tab) {
      case 0:
        final todays = _numberForDisplay(singles.where((d) => (d['date'] ?? d['match_date']) == today).toList());
        return _list(todays, empty: 'Na dziś nie ma jeszcze opublikowanych typów SOLO.');
      case 1:
        final todays = _numberForDisplay(singles.where((d) => (d['date'] ?? d['match_date']) == today).toList());
        if (todays.isEmpty) return _message(Icons.query_stats, 'Analizy pojawią się po opublikowaniu typów SOLO.', null, null);
        return ListView(padding: const EdgeInsets.fromLTRB(16, 5, 16, 20), children: [
          for (final d in todays) ...[
            _singleCard(d, analysis: true),
            const SizedBox(height: 12),
          ]
        ]);
      case 2:
        return _resultsPage();
      case 3:
        return _statsPage();
      case 4:
        return _triviaPage();
      case 5:
        return const SharedChatPage();
      case 6:
        return const AlertSettingsPage();
      default:
        return _message(Icons.error_outline, 'Nie znaleziono tej zakładki.', null, null);
    }
  }

  Widget _resultsPage() {
    final results = _numberForDisplay(
      singles.where((p) {
        final date = (p['date'] ?? p['match_date'] ?? '').toString();
        return date.isNotEmpty && date.compareTo(today) <= 0;
      }).toList(),
      newestFirst: true,
    );
    return _list(results, empty: 'Nie ma jeszcze meczów do pokazania. Rozliczone spotkania pojawią się tutaj automatycznie.');
  }

  double _numericOdds(Map<String, dynamic> pick) {
    final value = pick['odds'];
    if (value is num) return value.toDouble();
    return double.tryParse(value?.toString().replaceAll(',', '.') ?? '') ?? 0;
  }

  Widget _statCard(IconData icon, String label, String value, String note) {
    return SizedBox(
      width: (MediaQuery.of(context).size.width - 45) / 2,
      child: Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(15), border: Border.all(color: Colors.white12)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(icon, color: red, size: 21),
          const SizedBox(height: 10),
          Text(value, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w900)),
          const SizedBox(height: 3),
          Text(label, style: const TextStyle(color: Colors.white70, fontSize: 10, fontWeight: FontWeight.w800)),
          const SizedBox(height: 3),
          Text(note, style: const TextStyle(color: Colors.white38, fontSize: 9)),
        ]),
      ),
    );
  }

  Widget _statsPage() {
    final settled = singles.where((p) {
      final status = (p['result_status'] ?? '').toString();
      return p['settled'] == true || status == 'won' || status == 'lost';
    }).toList();
    final wins = settled.where((p) => p['won'] == true || p['result_status'] == 'won').length;
    final losses = settled.where((p) => p['won'] == false || p['result_status'] == 'lost').length;
    final pending = singles.length - settled.length;
    final winRate = settled.isEmpty ? 0.0 : wins * 100 / settled.length;
    final oddsValues = settled.map(_numericOdds).where((v) => v > 1).toList();
    final averageOdds = oddsValues.isEmpty ? 0.0 : oddsValues.reduce((a, b) => a + b) / oddsValues.length;
    var profit = 0.0;
    for (final p in settled) {
      final won = p['won'] == true || p['result_status'] == 'won';
      profit += won ? (_numericOdds(p) > 1 ? _numericOdds(p) - 1 : 0) : -1;
    }
    final yieldValue = settled.isEmpty ? 0.0 : profit * 100 / settled.length;

    final leagues = <String, Map<String, num>>{};
    for (final p in settled) {
      final name = (p['league'] ?? '').toString().trim();
      final league = name.isEmpty ? 'Liga niepodana' : name;
      final stats = leagues.putIfAbsent(league, () => {'played': 0, 'won': 0, 'lost': 0, 'profit': 0});
      stats['played'] = (stats['played'] ?? 0) + 1;
      final won = p['won'] == true || p['result_status'] == 'won';
      if (won) {
        stats['won'] = (stats['won'] ?? 0) + 1;
        stats['profit'] = (stats['profit'] ?? 0) + (_numericOdds(p) > 1 ? _numericOdds(p) - 1 : 0);
      } else {
        stats['lost'] = (stats['lost'] ?? 0) + 1;
        stats['profit'] = (stats['profit'] ?? 0) - 1;
      }
    }
    final ranking = leagues.entries.toList()
      ..sort((a, b) => (b.value['profit'] ?? 0).compareTo(a.value['profit'] ?? 0));

    return RefreshIndicator(
      color: red,
      onRefresh: refresh,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
        children: [
          Row(children: [
            const Icon(Icons.insights, color: red, size: 21),
            const SizedBox(width: 8),
            const Text('SKUTECZNOŚĆ TYPÓW SOLO', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: .8)),
          ]),
          const SizedBox(height: 5),
          const Text('Statystyki liczone wyłącznie z rozliczonych typów. Bilans przy stałej stawce 1 jednostki na typ.', style: TextStyle(color: Colors.white54, fontSize: 10, height: 1.4)),
          const SizedBox(height: 13),
          Wrap(spacing: 10, runSpacing: 10, children: [
            _statCard(Icons.check_circle_outline, 'SKUTECZNOŚĆ', '${winRate.toStringAsFixed(1)}%', '$wins wygranych · $losses przegranych'),
            _statCard(Icons.account_balance_wallet_outlined, 'BILANS', '${profit >= 0 ? '+' : ''}${profit.toStringAsFixed(2)} u', 'Yield ${yieldValue >= 0 ? '+' : ''}${yieldValue.toStringAsFixed(1)}%'),
            _statCard(Icons.pending_actions, 'OCZEKUJĄCE', '$pending', 'Jeszcze nierozliczone'),
            _statCard(Icons.show_chart, 'ŚREDNI KURS', averageOdds > 0 ? averageOdds.toStringAsFixed(2) : '—', '${settled.length} rozliczonych typów'),
          ]),
          const SizedBox(height: 22),
          Row(children: [
            const Icon(Icons.leaderboard_outlined, color: red, size: 21),
            const SizedBox(width: 8),
            const Text('RANKING LIG', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: .8)),
          ]),
          const SizedBox(height: 5),
          const Text('Kolejność według bilansu. Przy małej liczbie meczów wyniki traktuj orientacyjnie.', style: TextStyle(color: Colors.white54, fontSize: 10)),
          const SizedBox(height: 10),
          if (ranking.isEmpty)
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(14)),
              child: const Text('Ranking pojawi się, gdy typy z poszczególnych lig zostaną rozliczone.', style: TextStyle(color: Colors.white60, fontSize: 12)),
            ),
          for (var i = 0; i < ranking.length; i++) ...[
            Container(
              margin: const EdgeInsets.only(bottom: 8),
              padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 12),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(13), border: Border.all(color: Colors.white10)),
              child: Row(children: [
                Container(
                  width: 28, height: 28,
                  alignment: Alignment.center,
                  decoration: BoxDecoration(color: red.withValues(alpha: .14), borderRadius: BorderRadius.circular(9)),
                  child: Text('${i + 1}', style: const TextStyle(color: red, fontWeight: FontWeight.w900)),
                ),
                const SizedBox(width: 10),
                Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(ranking[i].key, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 12)),
                  Text('${ranking[i].value['played']} typów · ${ranking[i].value['won']}W / ${ranking[i].value['lost']}L', style: const TextStyle(color: Colors.white54, fontSize: 9)),
                ])),
                Text('${(ranking[i].value['profit'] ?? 0) >= 0 ? '+' : ''}${(ranking[i].value['profit'] ?? 0).toStringAsFixed(2)} u',
                  style: TextStyle(color: (ranking[i].value['profit'] ?? 0) >= 0 ? Colors.greenAccent : red, fontWeight: FontWeight.w900)),
              ]),
            ),
          ],
        ],
      ),
    );
  }

  Widget _triviaPage() {
    final updated = newsUpdatedAt == null ? 'Jeszcze nie pobrano' :
      '${newsUpdatedAt!.hour.toString().padLeft(2, '0')}:${newsUpdatedAt!.minute.toString().padLeft(2, '0')}';
    return RefreshIndicator(
      color: red,
      onRefresh: loadFootballNews,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(16, 5, 16, 24),
        children: [
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              gradient: const LinearGradient(colors: [Color(0xFF31080D), Color(0xFF171717)]),
              borderRadius: BorderRadius.circular(16),
              border: Border.all(color: red.withValues(alpha: .55)),
            ),
            child: Row(children: [
              const Icon(Icons.public, color: red, size: 30),
              const SizedBox(width: 12),
              const Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('PIŁKARSKIE WIEŚCI Z DZISIAJ', style: TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1.0)),
                SizedBox(height: 4),
                Text('Materiały opublikowane dzisiaj. Każdy wpis ma datę i — jeśli źródło udostępnia — zdjęcie.', style: TextStyle(color: Colors.white70, fontSize: 12)),
              ])),
              IconButton(onPressed: newsLoading ? null : loadFootballNews, icon: const Icon(Icons.refresh, color: red), tooltip: 'Pobierz aktualności'),
            ]),
          ),
          const SizedBox(height: 8),
          Text('POBRANO: $updated  ·  TYLKO DZISIEJSZE PUBLIKACJE', style: const TextStyle(color: Colors.white38, fontSize: 9, fontWeight: FontWeight.w700)),
          const SizedBox(height: 12),
          if (newsLoading && footballNews.isEmpty)
            const Padding(padding: EdgeInsets.all(30), child: Center(child: CircularProgressIndicator(color: red))),
          if (newsError != null)
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(14)),
              child: Column(children: [
                Text(newsError!, textAlign: TextAlign.center, style: const TextStyle(color: Colors.white70)),
                const SizedBox(height: 10),
                ElevatedButton(onPressed: newsLoading ? null : loadFootballNews, style: ElevatedButton.styleFrom(backgroundColor: red, foregroundColor: Colors.white), child: const Text('SPRÓBUJ PONOWNIE')),
              ]),
            ),
          for (final item in footballNews) ...[
            Container(
              padding: const EdgeInsets.all(15),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(15), border: Border.all(color: Colors.white12)),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(item['source'] ?? 'Wiadomości piłkarskie', style: const TextStyle(color: red, fontSize: 10, fontWeight: FontWeight.w900)),
                if ((item['image'] ?? '').isNotEmpty) ...[
                  const SizedBox(height: 9),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(11),
                    child: Image.network(
                      item['image']!,
                      width: double.infinity,
                      height: 180,
                      fit: BoxFit.cover,
                      errorBuilder: (_, __, ___) => const SizedBox.shrink(),
                    ),
                  ),
                ],
                const SizedBox(height: 7),
                Text(item['title'] ?? '', style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w900, height: 1.3)),
                if ((item['description'] ?? '').isNotEmpty) ...[
                  const SizedBox(height: 7),
                  Text(item['description']!, maxLines: 4, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Colors.white70, fontSize: 12, height: 1.4)),
                ],
                const SizedBox(height: 8),
                Row(children: [
                  Expanded(child: Text(item['published'] ?? '', style: const TextStyle(color: Colors.white38, fontSize: 9))),
                  TextButton(onPressed: () async {
                    final uri = Uri.tryParse(item['link'] ?? '');
                    if (uri != null && uri.scheme == 'https') await launchUrl(uri, mode: LaunchMode.externalApplication);
                  }, child: const Text('CZYTAJ ARTYKUŁ', style: TextStyle(color: red, fontSize: 10, fontWeight: FontWeight.w900))),
                ]),
              ]),
            ),
            const SizedBox(height: 11),
          ],
          if (!newsLoading && footballNews.isEmpty && newsError == null)
            const Padding(padding: EdgeInsets.all(24), child: Text('Przeciągnij w dół, aby pobrać najnowsze wiadomości.', textAlign: TextAlign.center, style: TextStyle(color: Colors.white54))),
        ],
      ),
    );
  }

  Widget _list(List<Map<String,dynamic>> items, {required String empty}) {
    if (items.isEmpty) return _message(Icons.sports_soccer, empty, 'ODŚWIEŻ', refresh);
    final grouped = <String, List<Map<String,dynamic>>>{};
    for (final item in items) {
      final date = (item['date'] ?? item['match_date'] ?? '').toString();
      grouped.putIfAbsent(date, () => <Map<String,dynamic>>[]).add(item);
    }
    return RefreshIndicator(
      color: red,
      onRefresh: refresh,
      child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 22), children: [
        for (final entry in grouped.entries) ...[
          Container(
            margin: const EdgeInsets.only(top: 8, bottom: 11),
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
            decoration: BoxDecoration(
              color: const Color(0xFF26090D),
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: red.withValues(alpha: .75)),
            ),
            child: Row(children: [
              const Icon(Icons.calendar_month, color: red, size: 18),
              const SizedBox(width: 9),
              Expanded(child: Text(
                entry.key.isEmpty ? 'DATA NIEPODANA' : 'MECZE Z DNIA  ${entry.key}',
                style: const TextStyle(color: Colors.white, fontSize: 13, fontWeight: FontWeight.w900, letterSpacing: .8),
              )),
              Text('${entry.value.length} TYPÓW', style: const TextStyle(color: Colors.white60, fontSize: 9, fontWeight: FontWeight.w800)),
            ]),
          ),
          for (final d in entry.value) ...[
            _singleCard(d),
            const SizedBox(height: 12),
          ],
        ],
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
), ''));
    final uri=base.replace(
      scheme:base.scheme=='https'?'wss':'ws',
      path:'${base.path.replaceFirst(RegExp(r'/+
    final r=await http.post(Uri.parse('${apiBaseUrl.replaceFirst(RegExp(r'/+$'), '')}/api/chat'),
      headers:{'content-type':'application/json','authorization':'Bearer ${token.value}'},
      body:jsonEncode({'nickname':nickname,'message':message})).timeout(const Duration(seconds:12));
    final d=jsonDecode(r.body);
    if(r.statusCode==401){await logout();throw Exception('Sesja wygasła. Zaloguj się ponownie.');}
    if(r.statusCode<200||r.statusCode>=300)throw Exception(d is Map?d['error']?.toString()??'Nie udało się wysłać wiadomości.':'Nie udało się wysłać wiadomości.');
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
  await BttsNotifications.init();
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
        // The bull artwork already carries the BTTS branding; do not repeat it below.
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

class SharedChatPage extends StatefulWidget {
  const SharedChatPage({super.key});
  @override
  State<SharedChatPage> createState() => _SharedChatPageState();
}

class _SharedChatPageState extends State<SharedChatPage> {
  final input=TextEditingController();
  final scroll=ScrollController();
  Timer? poller;
  List<Map<String,dynamic>> messages=[];
  String nickname='';
  String? error;
  int activeUsers=0;
  bool loading=true, sending=false;

  @override
  void initState(){super.initState();_start();}
  Future<void> _start() async {
    final prefs=await SharedPreferences.getInstance();
    nickname=prefs.getString('btts_chat_nickname')??'';
    if(nickname.isEmpty && mounted){
      final c=TextEditingController();
      final chosen=await showDialog<String>(context:context,barrierDismissible:false,builder:(ctx)=>AlertDialog(
        backgroundColor:panel,title:const Text('USTAW NICK DO CZATU'),
        content:TextField(controller:c,maxLength:24,decoration:const InputDecoration(hintText:'Np. FanBTTS')),
        actions:[ElevatedButton(style:ElevatedButton.styleFrom(backgroundColor:red,foregroundColor:Colors.white),
          onPressed:()=>Navigator.pop(ctx,c.text.trim()),child:const Text('ZAPISZ NICK'))],
      ));
      c.dispose();
      if(chosen==null||chosen.trim().length<2){
        if(mounted) setState(()=>error='Wpisz nick składający się z co najmniej 2 znaków.');
        return;
      }
      nickname=chosen.trim();
      await prefs.setString('btts_chat_nickname',nickname);
    }
    await _load();
    poller=Timer.periodic(const Duration(seconds:5),(_)=>_load());
  }

  Future<void> _load() async {
    try{
      final data=await ApiSession.chatMessages();
      if(!mounted)return;
      final rows=(data['messages'] as List? ?? []).whereType<Map>().map((e)=>Map<String,dynamic>.from(e)).toList();
      setState(() { messages=rows; activeUsers=(data['active_users'] as num?)?.toInt()??0; error=null; loading=false; });
    }catch(e){
      if(mounted)setState(() { error=e.toString().replaceFirst('Exception: ',''); loading=false; });
    }
  }

  Future<void> _send() async {
    final value=input.text.trim();
    if(value.isEmpty||sending)return;
    setState(()=>sending=true);
    try{
      await ApiSession.chatSend(nickname,value);
      input.clear();
      await _load();
      if(scroll.hasClients)scroll.animateTo(scroll.position.maxScrollExtent,duration:const Duration(milliseconds:220),curve:Curves.easeOut);
    }catch(e){
      if(mounted)ScaffoldMessenger.of(context).showSnackBar(SnackBar(content:Text(e.toString().replaceFirst('Exception: ',''))));
    }finally{if(mounted)setState(()=>sending=false);}
  }

  @override
  void dispose(){poller?.cancel();input.dispose();scroll.dispose();super.dispose();}

  @override
  Widget build(BuildContext context)=>Column(children:[
    Padding(padding:const EdgeInsets.fromLTRB(16,0,16,10),child:Container(
      padding:const EdgeInsets.all(12),
      decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(13),border:Border.all(color:red.withValues(alpha:.35))),
      child:Row(children:[
        const Icon(Icons.groups,color:red),const SizedBox(width:8),
        const Expanded(child:Text('WSPÓLNY CZAT BTTS',style:TextStyle(fontWeight:FontWeight.w900))),
        Container(width:7,height:7,decoration:const BoxDecoration(color:Colors.greenAccent,shape:BoxShape.circle)),
        const SizedBox(width:5),Text('$activeUsers aktywnych',style:const TextStyle(color:Colors.white60,fontSize:11)),
      ]))),
    if(error!=null)Padding(padding:const EdgeInsets.symmetric(horizontal:16,vertical:4),child:Text(error!,style:const TextStyle(color:Colors.orangeAccent,fontSize:12))),
    Expanded(child:loading&&messages.isEmpty
      ? const Center(child:CircularProgressIndicator(color:red))
      : messages.isEmpty
        ? const Center(child:Text('Jeszcze cisza na czacie. Napisz pierwszy! ⚽',style:TextStyle(color:Colors.white60)))
        : ListView.builder(controller:scroll,padding:const EdgeInsets.fromLTRB(14,4,14,12),itemCount:messages.length,
          itemBuilder:(ctx,i){
            final m=messages[i];
            final dt=DateTime.tryParse(m['created_at']?.toString()??'')?.toLocal();
            final stamp=dt==null?'':dt.hour.toString().padLeft(2,'0')+':'+dt.minute.toString().padLeft(2,'0');
            return Container(margin:const EdgeInsets.only(bottom:9),padding:const EdgeInsets.all(12),
              decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(13),border:Border.all(color:Colors.white10)),
              child:Column(crossAxisAlignment:CrossAxisAlignment.start,children:[
                Row(children:[Expanded(child:Text(m['nickname']?.toString()??'Użytkownik',style:const TextStyle(color:red,fontWeight:FontWeight.w900))),
                  Text(stamp,style:const TextStyle(color:Colors.white38,fontSize:10))]),
                const SizedBox(height:5),Text(m['message']?.toString()??'',style:const TextStyle(fontSize:14,height:1.3)),
              ]));
          })),
    SafeArea(top:false,child:Padding(padding:const EdgeInsets.fromLTRB(12,7,12,8),child:Row(children:[
      Expanded(child:TextField(controller:input,maxLength:500,minLines:1,maxLines:4,textCapitalization:TextCapitalization.sentences,
        decoration:InputDecoration(counterText:'',hintText:'Napisz wiadomość...',filled:true,fillColor:panel,
          border:OutlineInputBorder(borderRadius:BorderRadius.circular(14),borderSide:BorderSide.none),
          contentPadding:const EdgeInsets.symmetric(horizontal:14,vertical:12)),
        onSubmitted:(_)=>_send())),
      const SizedBox(width:8),
      IconButton.filled(onPressed:sending?null:_send,style:IconButton.styleFrom(backgroundColor:red),
        icon:sending?const SizedBox(width:18,height:18,child:CircularProgressIndicator(strokeWidth:2,color:Colors.white)):const Icon(Icons.send)),
    ]))),
  ]);
}

class Dashboard extends StatefulWidget {
  const Dashboard({super.key});
  @override
  State<Dashboard> createState() => _DashboardState();
}


class AlertSettingsPage extends StatefulWidget {
  const AlertSettingsPage({super.key});
  @override
  State<AlertSettingsPage> createState()=>_AlertSettingsPageState();
}
class _AlertSettingsPageState extends State<AlertSettingsPage> {
  bool newPick=true, settled=true, ready=false;
  @override
  void initState(){super.initState();_load();}
  Future<void> _load() async {
    newPick=await BttsNotifications.enabled('btts_alert_new_pick');
    settled=await BttsNotifications.enabled('btts_alert_settled');
    if(mounted)setState(()=>ready=true);
  }
  Widget _item(IconData icon,String title,String desc,bool value,ValueChanged<bool> change)=>Container(
    margin:const EdgeInsets.only(bottom:12),padding:const EdgeInsets.all(14),
    decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(14),border:Border.all(color:Colors.white12)),
    child:Row(children:[
      Icon(icon,color:red,size:26),const SizedBox(width:12),
      Expanded(child:Column(crossAxisAlignment:CrossAxisAlignment.start,children:[
        Text(title,style:const TextStyle(fontWeight:FontWeight.w900)),
        const SizedBox(height:4),Text(desc,style:const TextStyle(color:Colors.white60,fontSize:11)),
      ])),
      Switch(value:value,activeColor:red,onChanged:change),
    ]));
  @override
  Widget build(BuildContext context)=>!ready?const Center(child:CircularProgressIndicator(color:red)):ListView(
    padding:const EdgeInsets.all(16),children:[
      _item(Icons.add_alert,'Nowy typ','Powiadomienie, gdy pojawi się nowy typ BTTS SOLO.',newPick,(v) async {
        await BttsNotifications.setEnabled('btts_alert_new_pick',v);setState(()=>newPick=v);
      }),
      _item(Icons.task_alt,'Rozliczenie typu','Powiadomienie, gdy typ zostanie rozliczony jako wygrany lub przegrany.',settled,(v) async {
        await BttsNotifications.setEnabled('btts_alert_settled',v);setState(()=>settled=v);
      }),
      const SizedBox(height:8),
      const Text('Aplikacja sprawdza aktualizacje co 2 minuty, gdy jest otwarta. Powiadomienia po zamknięciu aplikacji wymagają dodatkowej konfiguracji usługi push. Zezwól też na alerty BTTS w ustawieniach Androida.',style:TextStyle(color:Colors.white54,fontSize:11,height:1.5)),
    ]);
}

class _DashboardState extends State<Dashboard> {
  int tab = 0;
  Timer? alertPoller;
  bool loading = false;
  String? error;
  Map<String, dynamic> feed = {};
  List<Map<String, String>> footballNews = [];
  bool newsLoading = false;
  String? newsError;
  DateTime? newsUpdatedAt;
  List<Map<String, dynamic>> get singles => (feed['singles'] as List? ?? feed['picks'] as List? ?? []).whereType<Map>().map((e) => Map<String,dynamic>.from(e)).toList();
  String get today => feed['today']?.toString() ?? DateTime.now().toIso8601String().substring(0,10);

  static const _feedCacheKey = 'btts_mobile_feed_v1';
  static const _feedFetchedAtKey = 'btts_mobile_feed_fetched_at';
  static const _feedAttemptedAtKey = 'btts_mobile_feed_attempted_at';
  static const _feedCacheTtl = Duration(minutes: 15);
  static const _minimumManualRefreshGap = Duration(minutes: 15);

  @override
  void initState() {
    super.initState();
    loadCachedThenRefresh();
    alertPoller=Timer.periodic(const Duration(minutes:2),(_) {
      if(mounted && ApiSession.token.value!=null && !loading) refresh(force:true);
    });
  }
  @override
  void dispose(){alertPoller?.cancel();super.dispose();}

  String _xmlText(String input) {
    var value = input.replaceAll(RegExp(r'<!\[CDATA\[(.*?)\]\]>', dotAll: true), r'$1');
    value = value.replaceAll(RegExp(r'<[^>]+>'), ' ');
    value = value
      .replaceAll('&amp;', '&').replaceAll('&quot;', '"')
      .replaceAll('&#39;', "'").replaceAll('&apos;', "'")
      .replaceAll('&lt;', '<').replaceAll('&gt;', '>');
    value = value.replaceAllMapped(RegExp(r'&#(\d+);'), (m) => String.fromCharCode(int.parse(m[1]!)));
    value = value.replaceAllMapped(RegExp(r'&#x([0-9a-fA-F]+);'), (m) => String.fromCharCode(int.parse(m[1]!, radix: 16)));
    return value.replaceAll(RegExp(r'\s+'), ' ').trim();
  }

  String _rssTag(String item, String tag) {
    final match = RegExp('<$tag(?:\\s[^>]*)?>([\\s\\S]*?)</$tag>', caseSensitive: false).firstMatch(item);
    return match == null ? '' : _xmlText(match.group(1)!);
  }

  DateTime? _rssDate(String value) {
    try { return HttpDate.parse(value); } catch (_) { return DateTime.tryParse(value); }
  }


  String _rssImageUrl(String item) {
    final patterns = [
      RegExp(r'<media:thumbnail[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<media:content[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<enclosure[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<img[^>]+src="([^"]+)"', caseSensitive: false),
    ];
    for (final pattern in patterns) {
      final match = pattern.firstMatch(item);
      final value = match?.group(1)?.trim() ?? '';
      final uri = Uri.tryParse(value);
      if (uri != null && uri.scheme == 'https' && uri.host.isNotEmpty) return value;
    }
    return '';
  }

  bool _isTodayWarsaw(DateTime? date) {
    if (date == null) return false;
    final local = date.toLocal();
    final now = DateTime.now();
    return local.year == now.year && local.month == now.month && local.day == now.day;
  }

  Future<void> loadFootballNews() async {
    if (newsLoading) return;
    setState(() { newsLoading = true; newsError = null; });
    const urls = [
      'https://news.google.com/rss/search?q=pi%C5%82ka%20no%C5%BCna%20ciekawostki%20OR%20rekordy%20futbol&hl=pl&gl=PL&ceid=PL:pl',
      'https://news.google.com/rss/search?q=pi%C5%82ka%20no%C5%BCna%20najnowsze&hl=pl&gl=PL&ceid=PL:pl',
    ];
    try {
      final responses = await Future.wait(urls.map((url) => http.get(
        Uri.parse(url),
        headers: {'User-Agent': 'BTTS-Android/1.0'},
      ).timeout(const Duration(seconds: 18)).catchError((_) => http.Response('', 503))));
      final found = <Map<String, String>>[];
      for (final response in responses) {
        if (response.statusCode < 200 || response.statusCode >= 300) continue;
        final xml = response.body;
        for (final match in RegExp(r'<item>([\s\S]*?)</item>', caseSensitive: false).allMatches(xml)) {
          final item = match.group(1)!;
          final title = _rssTag(item, 'title');
          final link = _rssTag(item, 'link');
          if (title.isEmpty || link.isEmpty || found.any((x) => x['link'] == link)) continue;
          final source = _rssTag(item, 'source');
          final description = _rssTag(item, 'description');
          final published = _rssTag(item, 'pubDate');
          final publishedAt = _rssDate(published);
          // Show only articles published today in the phone's local (Polish) date.
          if (!_isTodayWarsaw(publishedAt)) continue;
          found.add({
            'title': title,
            'description': description,
            'link': link,
            'image': _rssImageUrl(item),
            'source': source.isEmpty ? 'Google News · wiadomości piłkarskie' : source,
            'published': published,
          });
        }
      }
      found.sort((a, b) {
        final da = _rssDate(a['published'] ?? '') ?? DateTime.fromMillisecondsSinceEpoch(0);
        final db = _rssDate(b['published'] ?? '') ?? DateTime.fromMillisecondsSinceEpoch(0);
        return db.compareTo(da);
      });
      if (!mounted) return;
      setState(() {
        footballNews = found.take(30).toList();
        newsUpdatedAt = DateTime.now();
        newsError = footballNews.isEmpty ? 'Nie udało się pobrać świeżych materiałów. Spróbuj ponownie za chwilę.' : null;
        newsLoading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() { newsError = 'Brak połączenia z serwisem wiadomości. Sprawdź internet i spróbuj ponownie.'; newsLoading = false; });
    }
  }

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
      await BttsNotifications.inspect(singles);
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
    final titles = ['DZISIEJSZE TYPY SOLO', 'ANALIZA MECZÓW', 'CENTRUM WYNIKÓW', 'STATYSTYKI', 'CIEKAWOSTKI PIŁKARSKIE', 'CZAT SPOŁECZNOŚCI BTTS', 'ALERTY BTTS'];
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
          IconButton(onPressed: ()=>setState(()=>tab=6), icon: const Icon(Icons.notifications_active_outlined,color:red), tooltip:'Alerty'),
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
            child: Row(children: [
              Container(
                width: 48, height: 48,
                decoration: BoxDecoration(color: red.withValues(alpha: .14), borderRadius: BorderRadius.circular(14)),
                child: Icon(
                  [Icons.today, Icons.analytics_outlined, Icons.sports_score, Icons.query_stats, Icons.lightbulb_outline, Icons.forum_outlined, Icons.notifications_active_outlined][tab],
                  color: red, size: 25,
                ),
              ),
              const SizedBox(width: 13),
              Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(titles[tab], style: const TextStyle(color: red, fontSize: 11, fontWeight: FontWeight.w900, letterSpacing: 1.2)),
                const SizedBox(height: 5),
                Text(
                  tab == 0 ? 'Dzisiejsze typy BTTS FT' :
                  tab == 1 ? 'Szczegóły i ocena modelu' :
                  tab == 2 ? 'Rezultaty i rozliczenia' :
                  tab == 3 ? 'Skuteczność i bilans' :
                  tab == 4 ? 'Świeże wiadomości z futbolu' : tab == 5 ? 'Wspólna rozmowa społeczności' : 'Powiadomienia o typach i wynikach',
                  style: const TextStyle(color: Colors.white70, fontSize: 11),
                ),
                const SizedBox(height: 4),
                Text('Aktualizacja: ${feed['updated_at'] ?? 'oczekuje na dane'}', style: const TextStyle(color: Colors.white38, fontSize: 9)),
              ])),
            ]),
          ),
        ),
        if (loading) const LinearProgressIndicator(color: red, minHeight: 2),
        Expanded(child: _page()),
      ])),
      bottomNavigationBar: NavigationBar(
        selectedIndex: tab,
        onDestinationSelected: (v) { setState(() => tab = v); if (v == 4) loadFootballNews(); },
        destinations: const [
          NavigationDestination(icon: Icon(Icons.today_outlined), selectedIcon: Icon(Icons.today), label: 'Dzisiaj'),
          NavigationDestination(icon: Icon(Icons.analytics_outlined), selectedIcon: Icon(Icons.analytics), label: 'Analiza'),
          NavigationDestination(icon: Icon(Icons.sports_score_outlined), selectedIcon: Icon(Icons.sports_score), label: 'Wyniki'),
          NavigationDestination(icon: Icon(Icons.query_stats_outlined), selectedIcon: Icon(Icons.query_stats), label: 'Statystyki'),
          NavigationDestination(icon: Icon(Icons.lightbulb_outline), selectedIcon: Icon(Icons.lightbulb), label: 'Wieści'),
          NavigationDestination(icon: Icon(Icons.forum_outlined), selectedIcon: Icon(Icons.forum), label: 'Czat'),
          NavigationDestination(icon: Icon(Icons.notifications_none), selectedIcon: Icon(Icons.notifications_active), label: 'Alerty'),
        ],
      ),
    );
  }

  List<Map<String,dynamic>> _numberForDisplay(List<Map<String,dynamic>> items, {bool newestFirst = false}) {
    // Preserve the number assigned when the pick was published.
    // Settlement status must never affect numbering or card order.
    final numbered = <Map<String,dynamic>>[];
    final fallbackCounters = <String,int>{};
    for (final original in items) {
      final item = Map<String,dynamic>.from(original);
      final date = (item['date'] ?? item['match_date'] ?? '').toString();
      final rawNumber = item['number'];
      final existingNumber = rawNumber is num
          ? rawNumber.toInt()
          : int.tryParse(rawNumber?.toString() ?? '');
      if (existingNumber != null && existingNumber > 0) {
        item['number'] = existingNumber;
      } else {
        final next = (fallbackCounters[date] ?? 0) + 1;
        fallbackCounters[date] = next;
        item['number'] = next;
      }
      numbered.add(item);
    }
    numbered.sort((a, b) {
      final dateA = (a['date'] ?? a['match_date'] ?? '').toString();
      final dateB = (b['date'] ?? b['match_date'] ?? '').toString();
      final dateOrder = newestFirst ? dateB.compareTo(dateA) : dateA.compareTo(dateB);
      if (dateOrder != 0) return dateOrder;
      final numberA = (a['number'] as num).toInt();
      final numberB = (b['number'] as num).toInt();
      return numberA.compareTo(numberB);
    });
    return numbered;
  }

  Widget _page() {
    if (error != null && feed.isEmpty) return _message(Icons.cloud_off, error!, 'PONÓW PRÓBĘ', refresh);
    if (loading && feed.isEmpty) return const Center(child: CircularProgressIndicator(color: red));
    switch (tab) {
      case 0:
        final todays = _numberForDisplay(singles.where((d) => (d['date'] ?? d['match_date']) == today).toList());
        return _list(todays, empty: 'Na dziś nie ma jeszcze opublikowanych typów SOLO.');
      case 1:
        final todays = _numberForDisplay(singles.where((d) => (d['date'] ?? d['match_date']) == today).toList());
        if (todays.isEmpty) return _message(Icons.query_stats, 'Analizy pojawią się po opublikowaniu typów SOLO.', null, null);
        return ListView(padding: const EdgeInsets.fromLTRB(16, 5, 16, 20), children: [
          for (final d in todays) ...[
            _singleCard(d, analysis: true),
            const SizedBox(height: 12),
          ]
        ]);
      case 2:
        return _resultsPage();
      case 3:
        return _statsPage();
      case 4:
        return _triviaPage();
      case 5:
        return const SharedChatPage();
      case 6:
        return const AlertSettingsPage();
      default:
        return _message(Icons.error_outline, 'Nie znaleziono tej zakładki.', null, null);
    }
  }

  Widget _resultsPage() {
    final results = _numberForDisplay(
      singles.where((p) {
        final date = (p['date'] ?? p['match_date'] ?? '').toString();
        return date.isNotEmpty && date.compareTo(today) <= 0;
      }).toList(),
      newestFirst: true,
    );
    return _list(results, empty: 'Nie ma jeszcze meczów do pokazania. Rozliczone spotkania pojawią się tutaj automatycznie.');
  }

  double _numericOdds(Map<String, dynamic> pick) {
    final value = pick['odds'];
    if (value is num) return value.toDouble();
    return double.tryParse(value?.toString().replaceAll(',', '.') ?? '') ?? 0;
  }

  Widget _statCard(IconData icon, String label, String value, String note) {
    return SizedBox(
      width: (MediaQuery.of(context).size.width - 45) / 2,
      child: Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(15), border: Border.all(color: Colors.white12)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(icon, color: red, size: 21),
          const SizedBox(height: 10),
          Text(value, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w900)),
          const SizedBox(height: 3),
          Text(label, style: const TextStyle(color: Colors.white70, fontSize: 10, fontWeight: FontWeight.w800)),
          const SizedBox(height: 3),
          Text(note, style: const TextStyle(color: Colors.white38, fontSize: 9)),
        ]),
      ),
    );
  }

  Widget _statsPage() {
    final settled = singles.where((p) {
      final status = (p['result_status'] ?? '').toString();
      return p['settled'] == true || status == 'won' || status == 'lost';
    }).toList();
    final wins = settled.where((p) => p['won'] == true || p['result_status'] == 'won').length;
    final losses = settled.where((p) => p['won'] == false || p['result_status'] == 'lost').length;
    final pending = singles.length - settled.length;
    final winRate = settled.isEmpty ? 0.0 : wins * 100 / settled.length;
    final oddsValues = settled.map(_numericOdds).where((v) => v > 1).toList();
    final averageOdds = oddsValues.isEmpty ? 0.0 : oddsValues.reduce((a, b) => a + b) / oddsValues.length;
    var profit = 0.0;
    for (final p in settled) {
      final won = p['won'] == true || p['result_status'] == 'won';
      profit += won ? (_numericOdds(p) > 1 ? _numericOdds(p) - 1 : 0) : -1;
    }
    final yieldValue = settled.isEmpty ? 0.0 : profit * 100 / settled.length;

    final leagues = <String, Map<String, num>>{};
    for (final p in settled) {
      final name = (p['league'] ?? '').toString().trim();
      final league = name.isEmpty ? 'Liga niepodana' : name;
      final stats = leagues.putIfAbsent(league, () => {'played': 0, 'won': 0, 'lost': 0, 'profit': 0});
      stats['played'] = (stats['played'] ?? 0) + 1;
      final won = p['won'] == true || p['result_status'] == 'won';
      if (won) {
        stats['won'] = (stats['won'] ?? 0) + 1;
        stats['profit'] = (stats['profit'] ?? 0) + (_numericOdds(p) > 1 ? _numericOdds(p) - 1 : 0);
      } else {
        stats['lost'] = (stats['lost'] ?? 0) + 1;
        stats['profit'] = (stats['profit'] ?? 0) - 1;
      }
    }
    final ranking = leagues.entries.toList()
      ..sort((a, b) => (b.value['profit'] ?? 0).compareTo(a.value['profit'] ?? 0));

    return RefreshIndicator(
      color: red,
      onRefresh: refresh,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
        children: [
          Row(children: [
            const Icon(Icons.insights, color: red, size: 21),
            const SizedBox(width: 8),
            const Text('SKUTECZNOŚĆ TYPÓW SOLO', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: .8)),
          ]),
          const SizedBox(height: 5),
          const Text('Statystyki liczone wyłącznie z rozliczonych typów. Bilans przy stałej stawce 1 jednostki na typ.', style: TextStyle(color: Colors.white54, fontSize: 10, height: 1.4)),
          const SizedBox(height: 13),
          Wrap(spacing: 10, runSpacing: 10, children: [
            _statCard(Icons.check_circle_outline, 'SKUTECZNOŚĆ', '${winRate.toStringAsFixed(1)}%', '$wins wygranych · $losses przegranych'),
            _statCard(Icons.account_balance_wallet_outlined, 'BILANS', '${profit >= 0 ? '+' : ''}${profit.toStringAsFixed(2)} u', 'Yield ${yieldValue >= 0 ? '+' : ''}${yieldValue.toStringAsFixed(1)}%'),
            _statCard(Icons.pending_actions, 'OCZEKUJĄCE', '$pending', 'Jeszcze nierozliczone'),
            _statCard(Icons.show_chart, 'ŚREDNI KURS', averageOdds > 0 ? averageOdds.toStringAsFixed(2) : '—', '${settled.length} rozliczonych typów'),
          ]),
          const SizedBox(height: 22),
          Row(children: [
            const Icon(Icons.leaderboard_outlined, color: red, size: 21),
            const SizedBox(width: 8),
            const Text('RANKING LIG', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: .8)),
          ]),
          const SizedBox(height: 5),
          const Text('Kolejność według bilansu. Przy małej liczbie meczów wyniki traktuj orientacyjnie.', style: TextStyle(color: Colors.white54, fontSize: 10)),
          const SizedBox(height: 10),
          if (ranking.isEmpty)
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(14)),
              child: const Text('Ranking pojawi się, gdy typy z poszczególnych lig zostaną rozliczone.', style: TextStyle(color: Colors.white60, fontSize: 12)),
            ),
          for (var i = 0; i < ranking.length; i++) ...[
            Container(
              margin: const EdgeInsets.only(bottom: 8),
              padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 12),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(13), border: Border.all(color: Colors.white10)),
              child: Row(children: [
                Container(
                  width: 28, height: 28,
                  alignment: Alignment.center,
                  decoration: BoxDecoration(color: red.withValues(alpha: .14), borderRadius: BorderRadius.circular(9)),
                  child: Text('${i + 1}', style: const TextStyle(color: red, fontWeight: FontWeight.w900)),
                ),
                const SizedBox(width: 10),
                Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(ranking[i].key, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 12)),
                  Text('${ranking[i].value['played']} typów · ${ranking[i].value['won']}W / ${ranking[i].value['lost']}L', style: const TextStyle(color: Colors.white54, fontSize: 9)),
                ])),
                Text('${(ranking[i].value['profit'] ?? 0) >= 0 ? '+' : ''}${(ranking[i].value['profit'] ?? 0).toStringAsFixed(2)} u',
                  style: TextStyle(color: (ranking[i].value['profit'] ?? 0) >= 0 ? Colors.greenAccent : red, fontWeight: FontWeight.w900)),
              ]),
            ),
          ],
        ],
      ),
    );
  }

  Widget _triviaPage() {
    final updated = newsUpdatedAt == null ? 'Jeszcze nie pobrano' :
      '${newsUpdatedAt!.hour.toString().padLeft(2, '0')}:${newsUpdatedAt!.minute.toString().padLeft(2, '0')}';
    return RefreshIndicator(
      color: red,
      onRefresh: loadFootballNews,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(16, 5, 16, 24),
        children: [
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              gradient: const LinearGradient(colors: [Color(0xFF31080D), Color(0xFF171717)]),
              borderRadius: BorderRadius.circular(16),
              border: Border.all(color: red.withValues(alpha: .55)),
            ),
            child: Row(children: [
              const Icon(Icons.public, color: red, size: 30),
              const SizedBox(width: 12),
              const Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('PIŁKARSKIE WIEŚCI Z DZISIAJ', style: TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1.0)),
                SizedBox(height: 4),
                Text('Materiały opublikowane dzisiaj. Każdy wpis ma datę i — jeśli źródło udostępnia — zdjęcie.', style: TextStyle(color: Colors.white70, fontSize: 12)),
              ])),
              IconButton(onPressed: newsLoading ? null : loadFootballNews, icon: const Icon(Icons.refresh, color: red), tooltip: 'Pobierz aktualności'),
            ]),
          ),
          const SizedBox(height: 8),
          Text('POBRANO: $updated  ·  TYLKO DZISIEJSZE PUBLIKACJE', style: const TextStyle(color: Colors.white38, fontSize: 9, fontWeight: FontWeight.w700)),
          const SizedBox(height: 12),
          if (newsLoading && footballNews.isEmpty)
            const Padding(padding: EdgeInsets.all(30), child: Center(child: CircularProgressIndicator(color: red))),
          if (newsError != null)
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(14)),
              child: Column(children: [
                Text(newsError!, textAlign: TextAlign.center, style: const TextStyle(color: Colors.white70)),
                const SizedBox(height: 10),
                ElevatedButton(onPressed: newsLoading ? null : loadFootballNews, style: ElevatedButton.styleFrom(backgroundColor: red, foregroundColor: Colors.white), child: const Text('SPRÓBUJ PONOWNIE')),
              ]),
            ),
          for (final item in footballNews) ...[
            Container(
              padding: const EdgeInsets.all(15),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(15), border: Border.all(color: Colors.white12)),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(item['source'] ?? 'Wiadomości piłkarskie', style: const TextStyle(color: red, fontSize: 10, fontWeight: FontWeight.w900)),
                if ((item['image'] ?? '').isNotEmpty) ...[
                  const SizedBox(height: 9),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(11),
                    child: Image.network(
                      item['image']!,
                      width: double.infinity,
                      height: 180,
                      fit: BoxFit.cover,
                      errorBuilder: (_, __, ___) => const SizedBox.shrink(),
                    ),
                  ),
                ],
                const SizedBox(height: 7),
                Text(item['title'] ?? '', style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w900, height: 1.3)),
                if ((item['description'] ?? '').isNotEmpty) ...[
                  const SizedBox(height: 7),
                  Text(item['description']!, maxLines: 4, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Colors.white70, fontSize: 12, height: 1.4)),
                ],
                const SizedBox(height: 8),
                Row(children: [
                  Expanded(child: Text(item['published'] ?? '', style: const TextStyle(color: Colors.white38, fontSize: 9))),
                  TextButton(onPressed: () async {
                    final uri = Uri.tryParse(item['link'] ?? '');
                    if (uri != null && uri.scheme == 'https') await launchUrl(uri, mode: LaunchMode.externalApplication);
                  }, child: const Text('CZYTAJ ARTYKUŁ', style: TextStyle(color: red, fontSize: 10, fontWeight: FontWeight.w900))),
                ]),
              ]),
            ),
            const SizedBox(height: 11),
          ],
          if (!newsLoading && footballNews.isEmpty && newsError == null)
            const Padding(padding: EdgeInsets.all(24), child: Text('Przeciągnij w dół, aby pobrać najnowsze wiadomości.', textAlign: TextAlign.center, style: TextStyle(color: Colors.white54))),
        ],
      ),
    );
  }

  Widget _list(List<Map<String,dynamic>> items, {required String empty}) {
    if (items.isEmpty) return _message(Icons.sports_soccer, empty, 'ODŚWIEŻ', refresh);
    final grouped = <String, List<Map<String,dynamic>>>{};
    for (final item in items) {
      final date = (item['date'] ?? item['match_date'] ?? '').toString();
      grouped.putIfAbsent(date, () => <Map<String,dynamic>>[]).add(item);
    }
    return RefreshIndicator(
      color: red,
      onRefresh: refresh,
      child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 22), children: [
        for (final entry in grouped.entries) ...[
          Container(
            margin: const EdgeInsets.only(top: 8, bottom: 11),
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
            decoration: BoxDecoration(
              color: const Color(0xFF26090D),
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: red.withValues(alpha: .75)),
            ),
            child: Row(children: [
              const Icon(Icons.calendar_month, color: red, size: 18),
              const SizedBox(width: 9),
              Expanded(child: Text(
                entry.key.isEmpty ? 'DATA NIEPODANA' : 'MECZE Z DNIA  ${entry.key}',
                style: const TextStyle(color: Colors.white, fontSize: 13, fontWeight: FontWeight.w900, letterSpacing: .8),
              )),
              Text('${entry.value.length} TYPÓW', style: const TextStyle(color: Colors.white60, fontSize: 9, fontWeight: FontWeight.w800)),
            ]),
          ),
          for (final d in entry.value) ...[
            _singleCard(d),
            const SizedBox(height: 12),
          ],
        ],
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
), '')}/api/chat/live',
      query:null,fragment:null,
    );
    return WebSocket.connect(uri.toString(),headers:{'authorization':'Bearer ${token.value}'})
      .timeout(const Duration(seconds:12));
  }
  static Future<void> chatSend(String nickname,String message) async {
    final r=await http.post(Uri.parse('${apiBaseUrl.replaceFirst(RegExp(r'/+$'), '')}/api/chat'),
      headers:{'content-type':'application/json','authorization':'Bearer ${token.value}'},
      body:jsonEncode({'nickname':nickname,'message':message})).timeout(const Duration(seconds:12));
    final d=jsonDecode(r.body);
    if(r.statusCode==401){await logout();throw Exception('Sesja wygasła. Zaloguj się ponownie.');}
    if(r.statusCode<200||r.statusCode>=300)throw Exception(d is Map?d['error']?.toString()??'Nie udało się wysłać wiadomości.':'Nie udało się wysłać wiadomości.');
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
  await BttsNotifications.init();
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
        // The bull artwork already carries the BTTS branding; do not repeat it below.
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

class SharedChatPage extends StatefulWidget {
  const SharedChatPage({super.key});
  @override
  State<SharedChatPage> createState() => _SharedChatPageState();
}

class _SharedChatPageState extends State<SharedChatPage> {
  final input=TextEditingController();
  final scroll=ScrollController();
  Timer? poller;
  List<Map<String,dynamic>> messages=[];
  String nickname='';
  String? error;
  int activeUsers=0;
  bool loading=true, sending=false;

  @override
  void initState(){super.initState();_start();}
  Future<void> _start() async {
    final prefs=await SharedPreferences.getInstance();
    nickname=prefs.getString('btts_chat_nickname')??'';
    if(nickname.isEmpty && mounted){
      final c=TextEditingController();
      final chosen=await showDialog<String>(context:context,barrierDismissible:false,builder:(ctx)=>AlertDialog(
        backgroundColor:panel,title:const Text('USTAW NICK DO CZATU'),
        content:TextField(controller:c,maxLength:24,decoration:const InputDecoration(hintText:'Np. FanBTTS')),
        actions:[ElevatedButton(style:ElevatedButton.styleFrom(backgroundColor:red,foregroundColor:Colors.white),
          onPressed:()=>Navigator.pop(ctx,c.text.trim()),child:const Text('ZAPISZ NICK'))],
      ));
      c.dispose();
      if(chosen==null||chosen.trim().length<2){
        if(mounted) setState(()=>error='Wpisz nick składający się z co najmniej 2 znaków.');
        return;
      }
      nickname=chosen.trim();
      await prefs.setString('btts_chat_nickname',nickname);
    }
    await _load();
    poller=Timer.periodic(const Duration(seconds:5),(_)=>_load());
  }

  Future<void> _load() async {
    try{
      final data=await ApiSession.chatMessages();
      if(!mounted)return;
      final rows=(data['messages'] as List? ?? []).whereType<Map>().map((e)=>Map<String,dynamic>.from(e)).toList();
      setState(() { messages=rows; activeUsers=(data['active_users'] as num?)?.toInt()??0; error=null; loading=false; });
    }catch(e){
      if(mounted)setState(() { error=e.toString().replaceFirst('Exception: ',''); loading=false; });
    }
  }

  Future<void> _send() async {
    final value=input.text.trim();
    if(value.isEmpty||sending)return;
    setState(()=>sending=true);
    try{
      await ApiSession.chatSend(nickname,value);
      input.clear();
      await _load();
      if(scroll.hasClients)scroll.animateTo(scroll.position.maxScrollExtent,duration:const Duration(milliseconds:220),curve:Curves.easeOut);
    }catch(e){
      if(mounted)ScaffoldMessenger.of(context).showSnackBar(SnackBar(content:Text(e.toString().replaceFirst('Exception: ',''))));
    }finally{if(mounted)setState(()=>sending=false);}
  }

  @override
  void dispose(){poller?.cancel();input.dispose();scroll.dispose();super.dispose();}

  @override
  Widget build(BuildContext context)=>Column(children:[
    Padding(padding:const EdgeInsets.fromLTRB(16,0,16,10),child:Container(
      padding:const EdgeInsets.all(12),
      decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(13),border:Border.all(color:red.withValues(alpha:.35))),
      child:Row(children:[
        const Icon(Icons.groups,color:red),const SizedBox(width:8),
        const Expanded(child:Text('WSPÓLNY CZAT BTTS',style:TextStyle(fontWeight:FontWeight.w900))),
        Container(width:7,height:7,decoration:const BoxDecoration(color:Colors.greenAccent,shape:BoxShape.circle)),
        const SizedBox(width:5),Text('$activeUsers aktywnych',style:const TextStyle(color:Colors.white60,fontSize:11)),
      ]))),
    if(error!=null)Padding(padding:const EdgeInsets.symmetric(horizontal:16,vertical:4),child:Text(error!,style:const TextStyle(color:Colors.orangeAccent,fontSize:12))),
    Expanded(child:loading&&messages.isEmpty
      ? const Center(child:CircularProgressIndicator(color:red))
      : messages.isEmpty
        ? const Center(child:Text('Jeszcze cisza na czacie. Napisz pierwszy! ⚽',style:TextStyle(color:Colors.white60)))
        : ListView.builder(controller:scroll,padding:const EdgeInsets.fromLTRB(14,4,14,12),itemCount:messages.length,
          itemBuilder:(ctx,i){
            final m=messages[i];
            final dt=DateTime.tryParse(m['created_at']?.toString()??'')?.toLocal();
            final stamp=dt==null?'':dt.hour.toString().padLeft(2,'0')+':'+dt.minute.toString().padLeft(2,'0');
            return Container(margin:const EdgeInsets.only(bottom:9),padding:const EdgeInsets.all(12),
              decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(13),border:Border.all(color:Colors.white10)),
              child:Column(crossAxisAlignment:CrossAxisAlignment.start,children:[
                Row(children:[Expanded(child:Text(m['nickname']?.toString()??'Użytkownik',style:const TextStyle(color:red,fontWeight:FontWeight.w900))),
                  Text(stamp,style:const TextStyle(color:Colors.white38,fontSize:10))]),
                const SizedBox(height:5),Text(m['message']?.toString()??'',style:const TextStyle(fontSize:14,height:1.3)),
              ]));
          })),
    SafeArea(top:false,child:Padding(padding:const EdgeInsets.fromLTRB(12,7,12,8),child:Row(children:[
      Expanded(child:TextField(controller:input,maxLength:500,minLines:1,maxLines:4,textCapitalization:TextCapitalization.sentences,
        decoration:InputDecoration(counterText:'',hintText:'Napisz wiadomość...',filled:true,fillColor:panel,
          border:OutlineInputBorder(borderRadius:BorderRadius.circular(14),borderSide:BorderSide.none),
          contentPadding:const EdgeInsets.symmetric(horizontal:14,vertical:12)),
        onSubmitted:(_)=>_send())),
      const SizedBox(width:8),
      IconButton.filled(onPressed:sending?null:_send,style:IconButton.styleFrom(backgroundColor:red),
        icon:sending?const SizedBox(width:18,height:18,child:CircularProgressIndicator(strokeWidth:2,color:Colors.white)):const Icon(Icons.send)),
    ]))),
  ]);
}

class Dashboard extends StatefulWidget {
  const Dashboard({super.key});
  @override
  State<Dashboard> createState() => _DashboardState();
}


class AlertSettingsPage extends StatefulWidget {
  const AlertSettingsPage({super.key});
  @override
  State<AlertSettingsPage> createState()=>_AlertSettingsPageState();
}
class _AlertSettingsPageState extends State<AlertSettingsPage> {
  bool newPick=true, settled=true, ready=false;
  @override
  void initState(){super.initState();_load();}
  Future<void> _load() async {
    newPick=await BttsNotifications.enabled('btts_alert_new_pick');
    settled=await BttsNotifications.enabled('btts_alert_settled');
    if(mounted)setState(()=>ready=true);
  }
  Widget _item(IconData icon,String title,String desc,bool value,ValueChanged<bool> change)=>Container(
    margin:const EdgeInsets.only(bottom:12),padding:const EdgeInsets.all(14),
    decoration:BoxDecoration(color:panel,borderRadius:BorderRadius.circular(14),border:Border.all(color:Colors.white12)),
    child:Row(children:[
      Icon(icon,color:red,size:26),const SizedBox(width:12),
      Expanded(child:Column(crossAxisAlignment:CrossAxisAlignment.start,children:[
        Text(title,style:const TextStyle(fontWeight:FontWeight.w900)),
        const SizedBox(height:4),Text(desc,style:const TextStyle(color:Colors.white60,fontSize:11)),
      ])),
      Switch(value:value,activeColor:red,onChanged:change),
    ]));
  @override
  Widget build(BuildContext context)=>!ready?const Center(child:CircularProgressIndicator(color:red)):ListView(
    padding:const EdgeInsets.all(16),children:[
      _item(Icons.add_alert,'Nowy typ','Powiadomienie, gdy pojawi się nowy typ BTTS SOLO.',newPick,(v) async {
        await BttsNotifications.setEnabled('btts_alert_new_pick',v);setState(()=>newPick=v);
      }),
      _item(Icons.task_alt,'Rozliczenie typu','Powiadomienie, gdy typ zostanie rozliczony jako wygrany lub przegrany.',settled,(v) async {
        await BttsNotifications.setEnabled('btts_alert_settled',v);setState(()=>settled=v);
      }),
      const SizedBox(height:8),
      const Text('Aplikacja sprawdza aktualizacje co 2 minuty, gdy jest otwarta. Powiadomienia po zamknięciu aplikacji wymagają dodatkowej konfiguracji usługi push. Zezwól też na alerty BTTS w ustawieniach Androida.',style:TextStyle(color:Colors.white54,fontSize:11,height:1.5)),
    ]);
}

class _DashboardState extends State<Dashboard> {
  int tab = 0;
  Timer? alertPoller;
  bool loading = false;
  String? error;
  Map<String, dynamic> feed = {};
  List<Map<String, String>> footballNews = [];
  bool newsLoading = false;
  String? newsError;
  DateTime? newsUpdatedAt;
  List<Map<String, dynamic>> get singles => (feed['singles'] as List? ?? feed['picks'] as List? ?? []).whereType<Map>().map((e) => Map<String,dynamic>.from(e)).toList();
  String get today => feed['today']?.toString() ?? DateTime.now().toIso8601String().substring(0,10);

  static const _feedCacheKey = 'btts_mobile_feed_v1';
  static const _feedFetchedAtKey = 'btts_mobile_feed_fetched_at';
  static const _feedAttemptedAtKey = 'btts_mobile_feed_attempted_at';
  static const _feedCacheTtl = Duration(minutes: 15);
  static const _minimumManualRefreshGap = Duration(minutes: 15);

  @override
  void initState() {
    super.initState();
    loadCachedThenRefresh();
    alertPoller=Timer.periodic(const Duration(minutes:2),(_) {
      if(mounted && ApiSession.token.value!=null && !loading) refresh(force:true);
    });
  }
  @override
  void dispose(){alertPoller?.cancel();super.dispose();}

  String _xmlText(String input) {
    var value = input.replaceAll(RegExp(r'<!\[CDATA\[(.*?)\]\]>', dotAll: true), r'$1');
    value = value.replaceAll(RegExp(r'<[^>]+>'), ' ');
    value = value
      .replaceAll('&amp;', '&').replaceAll('&quot;', '"')
      .replaceAll('&#39;', "'").replaceAll('&apos;', "'")
      .replaceAll('&lt;', '<').replaceAll('&gt;', '>');
    value = value.replaceAllMapped(RegExp(r'&#(\d+);'), (m) => String.fromCharCode(int.parse(m[1]!)));
    value = value.replaceAllMapped(RegExp(r'&#x([0-9a-fA-F]+);'), (m) => String.fromCharCode(int.parse(m[1]!, radix: 16)));
    return value.replaceAll(RegExp(r'\s+'), ' ').trim();
  }

  String _rssTag(String item, String tag) {
    final match = RegExp('<$tag(?:\\s[^>]*)?>([\\s\\S]*?)</$tag>', caseSensitive: false).firstMatch(item);
    return match == null ? '' : _xmlText(match.group(1)!);
  }

  DateTime? _rssDate(String value) {
    try { return HttpDate.parse(value); } catch (_) { return DateTime.tryParse(value); }
  }


  String _rssImageUrl(String item) {
    final patterns = [
      RegExp(r'<media:thumbnail[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<media:content[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<enclosure[^>]*url="([^"]+)"', caseSensitive: false),
      RegExp(r'<img[^>]+src="([^"]+)"', caseSensitive: false),
    ];
    for (final pattern in patterns) {
      final match = pattern.firstMatch(item);
      final value = match?.group(1)?.trim() ?? '';
      final uri = Uri.tryParse(value);
      if (uri != null && uri.scheme == 'https' && uri.host.isNotEmpty) return value;
    }
    return '';
  }

  bool _isTodayWarsaw(DateTime? date) {
    if (date == null) return false;
    final local = date.toLocal();
    final now = DateTime.now();
    return local.year == now.year && local.month == now.month && local.day == now.day;
  }

  Future<void> loadFootballNews() async {
    if (newsLoading) return;
    setState(() { newsLoading = true; newsError = null; });
    const urls = [
      'https://news.google.com/rss/search?q=pi%C5%82ka%20no%C5%BCna%20ciekawostki%20OR%20rekordy%20futbol&hl=pl&gl=PL&ceid=PL:pl',
      'https://news.google.com/rss/search?q=pi%C5%82ka%20no%C5%BCna%20najnowsze&hl=pl&gl=PL&ceid=PL:pl',
    ];
    try {
      final responses = await Future.wait(urls.map((url) => http.get(
        Uri.parse(url),
        headers: {'User-Agent': 'BTTS-Android/1.0'},
      ).timeout(const Duration(seconds: 18)).catchError((_) => http.Response('', 503))));
      final found = <Map<String, String>>[];
      for (final response in responses) {
        if (response.statusCode < 200 || response.statusCode >= 300) continue;
        final xml = response.body;
        for (final match in RegExp(r'<item>([\s\S]*?)</item>', caseSensitive: false).allMatches(xml)) {
          final item = match.group(1)!;
          final title = _rssTag(item, 'title');
          final link = _rssTag(item, 'link');
          if (title.isEmpty || link.isEmpty || found.any((x) => x['link'] == link)) continue;
          final source = _rssTag(item, 'source');
          final description = _rssTag(item, 'description');
          final published = _rssTag(item, 'pubDate');
          final publishedAt = _rssDate(published);
          // Show only articles published today in the phone's local (Polish) date.
          if (!_isTodayWarsaw(publishedAt)) continue;
          found.add({
            'title': title,
            'description': description,
            'link': link,
            'image': _rssImageUrl(item),
            'source': source.isEmpty ? 'Google News · wiadomości piłkarskie' : source,
            'published': published,
          });
        }
      }
      found.sort((a, b) {
        final da = _rssDate(a['published'] ?? '') ?? DateTime.fromMillisecondsSinceEpoch(0);
        final db = _rssDate(b['published'] ?? '') ?? DateTime.fromMillisecondsSinceEpoch(0);
        return db.compareTo(da);
      });
      if (!mounted) return;
      setState(() {
        footballNews = found.take(30).toList();
        newsUpdatedAt = DateTime.now();
        newsError = footballNews.isEmpty ? 'Nie udało się pobrać świeżych materiałów. Spróbuj ponownie za chwilę.' : null;
        newsLoading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() { newsError = 'Brak połączenia z serwisem wiadomości. Sprawdź internet i spróbuj ponownie.'; newsLoading = false; });
    }
  }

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
      await BttsNotifications.inspect(singles);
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
    final titles = ['DZISIEJSZE TYPY SOLO', 'ANALIZA MECZÓW', 'CENTRUM WYNIKÓW', 'STATYSTYKI', 'CIEKAWOSTKI PIŁKARSKIE', 'CZAT SPOŁECZNOŚCI BTTS', 'ALERTY BTTS'];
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
          IconButton(onPressed: ()=>setState(()=>tab=6), icon: const Icon(Icons.notifications_active_outlined,color:red), tooltip:'Alerty'),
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
            child: Row(children: [
              Container(
                width: 48, height: 48,
                decoration: BoxDecoration(color: red.withValues(alpha: .14), borderRadius: BorderRadius.circular(14)),
                child: Icon(
                  [Icons.today, Icons.analytics_outlined, Icons.sports_score, Icons.query_stats, Icons.lightbulb_outline, Icons.forum_outlined, Icons.notifications_active_outlined][tab],
                  color: red, size: 25,
                ),
              ),
              const SizedBox(width: 13),
              Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(titles[tab], style: const TextStyle(color: red, fontSize: 11, fontWeight: FontWeight.w900, letterSpacing: 1.2)),
                const SizedBox(height: 5),
                Text(
                  tab == 0 ? 'Dzisiejsze typy BTTS FT' :
                  tab == 1 ? 'Szczegóły i ocena modelu' :
                  tab == 2 ? 'Rezultaty i rozliczenia' :
                  tab == 3 ? 'Skuteczność i bilans' :
                  tab == 4 ? 'Świeże wiadomości z futbolu' : tab == 5 ? 'Wspólna rozmowa społeczności' : 'Powiadomienia o typach i wynikach',
                  style: const TextStyle(color: Colors.white70, fontSize: 11),
                ),
                const SizedBox(height: 4),
                Text('Aktualizacja: ${feed['updated_at'] ?? 'oczekuje na dane'}', style: const TextStyle(color: Colors.white38, fontSize: 9)),
              ])),
            ]),
          ),
        ),
        if (loading) const LinearProgressIndicator(color: red, minHeight: 2),
        Expanded(child: _page()),
      ])),
      bottomNavigationBar: NavigationBar(
        selectedIndex: tab,
        onDestinationSelected: (v) { setState(() => tab = v); if (v == 4) loadFootballNews(); },
        destinations: const [
          NavigationDestination(icon: Icon(Icons.today_outlined), selectedIcon: Icon(Icons.today), label: 'Dzisiaj'),
          NavigationDestination(icon: Icon(Icons.analytics_outlined), selectedIcon: Icon(Icons.analytics), label: 'Analiza'),
          NavigationDestination(icon: Icon(Icons.sports_score_outlined), selectedIcon: Icon(Icons.sports_score), label: 'Wyniki'),
          NavigationDestination(icon: Icon(Icons.query_stats_outlined), selectedIcon: Icon(Icons.query_stats), label: 'Statystyki'),
          NavigationDestination(icon: Icon(Icons.lightbulb_outline), selectedIcon: Icon(Icons.lightbulb), label: 'Wieści'),
          NavigationDestination(icon: Icon(Icons.forum_outlined), selectedIcon: Icon(Icons.forum), label: 'Czat'),
          NavigationDestination(icon: Icon(Icons.notifications_none), selectedIcon: Icon(Icons.notifications_active), label: 'Alerty'),
        ],
      ),
    );
  }

  List<Map<String,dynamic>> _numberForDisplay(List<Map<String,dynamic>> items, {bool newestFirst = false}) {
    // Preserve the number assigned when the pick was published.
    // Settlement status must never affect numbering or card order.
    final numbered = <Map<String,dynamic>>[];
    final fallbackCounters = <String,int>{};
    for (final original in items) {
      final item = Map<String,dynamic>.from(original);
      final date = (item['date'] ?? item['match_date'] ?? '').toString();
      final rawNumber = item['number'];
      final existingNumber = rawNumber is num
          ? rawNumber.toInt()
          : int.tryParse(rawNumber?.toString() ?? '');
      if (existingNumber != null && existingNumber > 0) {
        item['number'] = existingNumber;
      } else {
        final next = (fallbackCounters[date] ?? 0) + 1;
        fallbackCounters[date] = next;
        item['number'] = next;
      }
      numbered.add(item);
    }
    numbered.sort((a, b) {
      final dateA = (a['date'] ?? a['match_date'] ?? '').toString();
      final dateB = (b['date'] ?? b['match_date'] ?? '').toString();
      final dateOrder = newestFirst ? dateB.compareTo(dateA) : dateA.compareTo(dateB);
      if (dateOrder != 0) return dateOrder;
      final numberA = (a['number'] as num).toInt();
      final numberB = (b['number'] as num).toInt();
      return numberA.compareTo(numberB);
    });
    return numbered;
  }

  Widget _page() {
    if (error != null && feed.isEmpty) return _message(Icons.cloud_off, error!, 'PONÓW PRÓBĘ', refresh);
    if (loading && feed.isEmpty) return const Center(child: CircularProgressIndicator(color: red));
    switch (tab) {
      case 0:
        final todays = _numberForDisplay(singles.where((d) => (d['date'] ?? d['match_date']) == today).toList());
        return _list(todays, empty: 'Na dziś nie ma jeszcze opublikowanych typów SOLO.');
      case 1:
        final todays = _numberForDisplay(singles.where((d) => (d['date'] ?? d['match_date']) == today).toList());
        if (todays.isEmpty) return _message(Icons.query_stats, 'Analizy pojawią się po opublikowaniu typów SOLO.', null, null);
        return ListView(padding: const EdgeInsets.fromLTRB(16, 5, 16, 20), children: [
          for (final d in todays) ...[
            _singleCard(d, analysis: true),
            const SizedBox(height: 12),
          ]
        ]);
      case 2:
        return _resultsPage();
      case 3:
        return _statsPage();
      case 4:
        return _triviaPage();
      case 5:
        return const SharedChatPage();
      case 6:
        return const AlertSettingsPage();
      default:
        return _message(Icons.error_outline, 'Nie znaleziono tej zakładki.', null, null);
    }
  }

  Widget _resultsPage() {
    final results = _numberForDisplay(
      singles.where((p) {
        final date = (p['date'] ?? p['match_date'] ?? '').toString();
        return date.isNotEmpty && date.compareTo(today) <= 0;
      }).toList(),
      newestFirst: true,
    );
    return _list(results, empty: 'Nie ma jeszcze meczów do pokazania. Rozliczone spotkania pojawią się tutaj automatycznie.');
  }

  double _numericOdds(Map<String, dynamic> pick) {
    final value = pick['odds'];
    if (value is num) return value.toDouble();
    return double.tryParse(value?.toString().replaceAll(',', '.') ?? '') ?? 0;
  }

  Widget _statCard(IconData icon, String label, String value, String note) {
    return SizedBox(
      width: (MediaQuery.of(context).size.width - 45) / 2,
      child: Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(15), border: Border.all(color: Colors.white12)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(icon, color: red, size: 21),
          const SizedBox(height: 10),
          Text(value, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w900)),
          const SizedBox(height: 3),
          Text(label, style: const TextStyle(color: Colors.white70, fontSize: 10, fontWeight: FontWeight.w800)),
          const SizedBox(height: 3),
          Text(note, style: const TextStyle(color: Colors.white38, fontSize: 9)),
        ]),
      ),
    );
  }

  Widget _statsPage() {
    final settled = singles.where((p) {
      final status = (p['result_status'] ?? '').toString();
      return p['settled'] == true || status == 'won' || status == 'lost';
    }).toList();
    final wins = settled.where((p) => p['won'] == true || p['result_status'] == 'won').length;
    final losses = settled.where((p) => p['won'] == false || p['result_status'] == 'lost').length;
    final pending = singles.length - settled.length;
    final winRate = settled.isEmpty ? 0.0 : wins * 100 / settled.length;
    final oddsValues = settled.map(_numericOdds).where((v) => v > 1).toList();
    final averageOdds = oddsValues.isEmpty ? 0.0 : oddsValues.reduce((a, b) => a + b) / oddsValues.length;
    var profit = 0.0;
    for (final p in settled) {
      final won = p['won'] == true || p['result_status'] == 'won';
      profit += won ? (_numericOdds(p) > 1 ? _numericOdds(p) - 1 : 0) : -1;
    }
    final yieldValue = settled.isEmpty ? 0.0 : profit * 100 / settled.length;

    final leagues = <String, Map<String, num>>{};
    for (final p in settled) {
      final name = (p['league'] ?? '').toString().trim();
      final league = name.isEmpty ? 'Liga niepodana' : name;
      final stats = leagues.putIfAbsent(league, () => {'played': 0, 'won': 0, 'lost': 0, 'profit': 0});
      stats['played'] = (stats['played'] ?? 0) + 1;
      final won = p['won'] == true || p['result_status'] == 'won';
      if (won) {
        stats['won'] = (stats['won'] ?? 0) + 1;
        stats['profit'] = (stats['profit'] ?? 0) + (_numericOdds(p) > 1 ? _numericOdds(p) - 1 : 0);
      } else {
        stats['lost'] = (stats['lost'] ?? 0) + 1;
        stats['profit'] = (stats['profit'] ?? 0) - 1;
      }
    }
    final ranking = leagues.entries.toList()
      ..sort((a, b) => (b.value['profit'] ?? 0).compareTo(a.value['profit'] ?? 0));

    return RefreshIndicator(
      color: red,
      onRefresh: refresh,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
        children: [
          Row(children: [
            const Icon(Icons.insights, color: red, size: 21),
            const SizedBox(width: 8),
            const Text('SKUTECZNOŚĆ TYPÓW SOLO', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: .8)),
          ]),
          const SizedBox(height: 5),
          const Text('Statystyki liczone wyłącznie z rozliczonych typów. Bilans przy stałej stawce 1 jednostki na typ.', style: TextStyle(color: Colors.white54, fontSize: 10, height: 1.4)),
          const SizedBox(height: 13),
          Wrap(spacing: 10, runSpacing: 10, children: [
            _statCard(Icons.check_circle_outline, 'SKUTECZNOŚĆ', '${winRate.toStringAsFixed(1)}%', '$wins wygranych · $losses przegranych'),
            _statCard(Icons.account_balance_wallet_outlined, 'BILANS', '${profit >= 0 ? '+' : ''}${profit.toStringAsFixed(2)} u', 'Yield ${yieldValue >= 0 ? '+' : ''}${yieldValue.toStringAsFixed(1)}%'),
            _statCard(Icons.pending_actions, 'OCZEKUJĄCE', '$pending', 'Jeszcze nierozliczone'),
            _statCard(Icons.show_chart, 'ŚREDNI KURS', averageOdds > 0 ? averageOdds.toStringAsFixed(2) : '—', '${settled.length} rozliczonych typów'),
          ]),
          const SizedBox(height: 22),
          Row(children: [
            const Icon(Icons.leaderboard_outlined, color: red, size: 21),
            const SizedBox(width: 8),
            const Text('RANKING LIG', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: .8)),
          ]),
          const SizedBox(height: 5),
          const Text('Kolejność według bilansu. Przy małej liczbie meczów wyniki traktuj orientacyjnie.', style: TextStyle(color: Colors.white54, fontSize: 10)),
          const SizedBox(height: 10),
          if (ranking.isEmpty)
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(14)),
              child: const Text('Ranking pojawi się, gdy typy z poszczególnych lig zostaną rozliczone.', style: TextStyle(color: Colors.white60, fontSize: 12)),
            ),
          for (var i = 0; i < ranking.length; i++) ...[
            Container(
              margin: const EdgeInsets.only(bottom: 8),
              padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 12),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(13), border: Border.all(color: Colors.white10)),
              child: Row(children: [
                Container(
                  width: 28, height: 28,
                  alignment: Alignment.center,
                  decoration: BoxDecoration(color: red.withValues(alpha: .14), borderRadius: BorderRadius.circular(9)),
                  child: Text('${i + 1}', style: const TextStyle(color: red, fontWeight: FontWeight.w900)),
                ),
                const SizedBox(width: 10),
                Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(ranking[i].key, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 12)),
                  Text('${ranking[i].value['played']} typów · ${ranking[i].value['won']}W / ${ranking[i].value['lost']}L', style: const TextStyle(color: Colors.white54, fontSize: 9)),
                ])),
                Text('${(ranking[i].value['profit'] ?? 0) >= 0 ? '+' : ''}${(ranking[i].value['profit'] ?? 0).toStringAsFixed(2)} u',
                  style: TextStyle(color: (ranking[i].value['profit'] ?? 0) >= 0 ? Colors.greenAccent : red, fontWeight: FontWeight.w900)),
              ]),
            ),
          ],
        ],
      ),
    );
  }

  Widget _triviaPage() {
    final updated = newsUpdatedAt == null ? 'Jeszcze nie pobrano' :
      '${newsUpdatedAt!.hour.toString().padLeft(2, '0')}:${newsUpdatedAt!.minute.toString().padLeft(2, '0')}';
    return RefreshIndicator(
      color: red,
      onRefresh: loadFootballNews,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(16, 5, 16, 24),
        children: [
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              gradient: const LinearGradient(colors: [Color(0xFF31080D), Color(0xFF171717)]),
              borderRadius: BorderRadius.circular(16),
              border: Border.all(color: red.withValues(alpha: .55)),
            ),
            child: Row(children: [
              const Icon(Icons.public, color: red, size: 30),
              const SizedBox(width: 12),
              const Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('PIŁKARSKIE WIEŚCI Z DZISIAJ', style: TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1.0)),
                SizedBox(height: 4),
                Text('Materiały opublikowane dzisiaj. Każdy wpis ma datę i — jeśli źródło udostępnia — zdjęcie.', style: TextStyle(color: Colors.white70, fontSize: 12)),
              ])),
              IconButton(onPressed: newsLoading ? null : loadFootballNews, icon: const Icon(Icons.refresh, color: red), tooltip: 'Pobierz aktualności'),
            ]),
          ),
          const SizedBox(height: 8),
          Text('POBRANO: $updated  ·  TYLKO DZISIEJSZE PUBLIKACJE', style: const TextStyle(color: Colors.white38, fontSize: 9, fontWeight: FontWeight.w700)),
          const SizedBox(height: 12),
          if (newsLoading && footballNews.isEmpty)
            const Padding(padding: EdgeInsets.all(30), child: Center(child: CircularProgressIndicator(color: red))),
          if (newsError != null)
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(14)),
              child: Column(children: [
                Text(newsError!, textAlign: TextAlign.center, style: const TextStyle(color: Colors.white70)),
                const SizedBox(height: 10),
                ElevatedButton(onPressed: newsLoading ? null : loadFootballNews, style: ElevatedButton.styleFrom(backgroundColor: red, foregroundColor: Colors.white), child: const Text('SPRÓBUJ PONOWNIE')),
              ]),
            ),
          for (final item in footballNews) ...[
            Container(
              padding: const EdgeInsets.all(15),
              decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(15), border: Border.all(color: Colors.white12)),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(item['source'] ?? 'Wiadomości piłkarskie', style: const TextStyle(color: red, fontSize: 10, fontWeight: FontWeight.w900)),
                if ((item['image'] ?? '').isNotEmpty) ...[
                  const SizedBox(height: 9),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(11),
                    child: Image.network(
                      item['image']!,
                      width: double.infinity,
                      height: 180,
                      fit: BoxFit.cover,
                      errorBuilder: (_, __, ___) => const SizedBox.shrink(),
                    ),
                  ),
                ],
                const SizedBox(height: 7),
                Text(item['title'] ?? '', style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w900, height: 1.3)),
                if ((item['description'] ?? '').isNotEmpty) ...[
                  const SizedBox(height: 7),
                  Text(item['description']!, maxLines: 4, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Colors.white70, fontSize: 12, height: 1.4)),
                ],
                const SizedBox(height: 8),
                Row(children: [
                  Expanded(child: Text(item['published'] ?? '', style: const TextStyle(color: Colors.white38, fontSize: 9))),
                  TextButton(onPressed: () async {
                    final uri = Uri.tryParse(item['link'] ?? '');
                    if (uri != null && uri.scheme == 'https') await launchUrl(uri, mode: LaunchMode.externalApplication);
                  }, child: const Text('CZYTAJ ARTYKUŁ', style: TextStyle(color: red, fontSize: 10, fontWeight: FontWeight.w900))),
                ]),
              ]),
            ),
            const SizedBox(height: 11),
          ],
          if (!newsLoading && footballNews.isEmpty && newsError == null)
            const Padding(padding: EdgeInsets.all(24), child: Text('Przeciągnij w dół, aby pobrać najnowsze wiadomości.', textAlign: TextAlign.center, style: TextStyle(color: Colors.white54))),
        ],
      ),
    );
  }

  Widget _list(List<Map<String,dynamic>> items, {required String empty}) {
    if (items.isEmpty) return _message(Icons.sports_soccer, empty, 'ODŚWIEŻ', refresh);
    final grouped = <String, List<Map<String,dynamic>>>{};
    for (final item in items) {
      final date = (item['date'] ?? item['match_date'] ?? '').toString();
      grouped.putIfAbsent(date, () => <Map<String,dynamic>>[]).add(item);
    }
    return RefreshIndicator(
      color: red,
      onRefresh: refresh,
      child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 22), children: [
        for (final entry in grouped.entries) ...[
          Container(
            margin: const EdgeInsets.only(top: 8, bottom: 11),
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
            decoration: BoxDecoration(
              color: const Color(0xFF26090D),
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: red.withValues(alpha: .75)),
            ),
            child: Row(children: [
              const Icon(Icons.calendar_month, color: red, size: 18),
              const SizedBox(width: 9),
              Expanded(child: Text(
                entry.key.isEmpty ? 'DATA NIEPODANA' : 'MECZE Z DNIA  ${entry.key}',
                style: const TextStyle(color: Colors.white, fontSize: 13, fontWeight: FontWeight.w900, letterSpacing: .8),
              )),
              Text('${entry.value.length} TYPÓW', style: const TextStyle(color: Colors.white60, fontSize: 9, fontWeight: FontWeight.w800)),
            ]),
          ),
          for (final d in entry.value) ...[
            _singleCard(d),
            const SizedBox(height: 12),
          ],
        ],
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
