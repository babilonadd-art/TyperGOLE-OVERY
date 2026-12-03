import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

const supabaseUrl = String.fromEnvironment('SUPABASE_URL');
const supabaseAnonKey = String.fromEnvironment('SUPABASE_ANON_KEY');

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  if (supabaseUrl.isNotEmpty && supabaseAnonKey.isNotEmpty) {
    await Supabase.initialize(url: supabaseUrl, anonKey: supabaseAnonKey);
  }
  runApp(const BttsDubleApp());
}

const red = Color(0xFFE32636);
const bg = Color(0xFF090909);
const panel = Color(0xFF171717);

class BttsDubleApp extends StatelessWidget {
  const BttsDubleApp({super.key});
  @override
  Widget build(BuildContext context) => MaterialApp(
    title: 'BTTS DUBLE',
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
    home: supabaseUrl.isEmpty || supabaseAnonKey.isEmpty ? const SetupRequired() : const AuthGate(),
  );
}

class SetupRequired extends StatelessWidget {
  const SetupRequired({super.key});
  @override
  Widget build(BuildContext context) => const Scaffold(
    backgroundColor: bg,
    body: Center(child: Padding(
      padding: EdgeInsets.all(28),
      child: Column(mainAxisSize: MainAxisSize.min, children: [
        Text('🐂', style: TextStyle(fontSize: 54)),
        SizedBox(height: 12),
        Text('BTTS DUBLE', style: TextStyle(color: red, fontSize: 24, fontWeight: FontWeight.w900)),
        SizedBox(height: 12),
        Text('Prywatny serwer nie został jeszcze skonfigurowany. Aplikacja nie pobiera publicznego pliku z typami.',
          textAlign: TextAlign.center, style: TextStyle(color: Colors.white70)),
      ]),
    )),
  );
}

class AuthGate extends StatelessWidget {
  const AuthGate({super.key});
  @override
  Widget build(BuildContext context) => StreamBuilder<AuthState>(
    stream: Supabase.instance.client.auth.onAuthStateChange,
    builder: (context, snapshot) {
      final session = Supabase.instance.client.auth.currentSession;
      final user = Supabase.instance.client.auth.currentUser;
      final mustSetPassword = user?.userMetadata?['must_set_password'] == true;
      return session == null ? const LoginPage() : (mustSetPassword ? const SetPasswordPage() : const Dashboard());
    },
  );
}

class SetPasswordPage extends StatefulWidget {
  const SetPasswordPage({super.key});
  @override
  State<SetPasswordPage> createState() => _SetPasswordPageState();
}
class _SetPasswordPageState extends State<SetPasswordPage> {
  final password = TextEditingController();
  final confirm = TextEditingController();
  String? message;
  bool busy = false;
  Future<void> savePassword() async {
    if (password.text.length < 8) { setState(() => message = 'Hasło musi mieć co najmniej 8 znaków.'); return; }
    if (password.text != confirm.text) { setState(() => message = 'Hasła nie są identyczne.'); return; }
    setState(() { busy = true; message = null; });
    try {
      await Supabase.instance.client.auth.updateUser(UserAttributes(
        password: password.text,
        data: {'must_set_password': false},
      ));
    } on AuthException catch (e) {
      setState(() => message = e.message);
    } catch (_) {
      setState(() => message = 'Nie udało się ustawić hasła. Spróbuj ponownie.');
    } finally { if (mounted) setState(() => busy = false); }
  }
  @override
  void dispose() { password.dispose(); confirm.dispose(); super.dispose(); }
  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: bg,
    body: SafeArea(child: Center(child: SingleChildScrollView(
      padding: const EdgeInsets.all(24),
      child: Column(mainAxisSize: MainAxisSize.min, children: [
        const Text('🐂', style: TextStyle(fontSize: 54)),
        const SizedBox(height: 10),
        const Text('USTAW HASŁO', style: TextStyle(color: red, fontSize: 23, fontWeight: FontWeight.w900)),
        const SizedBox(height: 8),
        const Text('To jednorazowy krok po otrzymaniu zaproszenia.', style: TextStyle(color: Colors.white60), textAlign: TextAlign.center),
        const SizedBox(height: 24),
        TextField(controller: password, obscureText: true, decoration: const InputDecoration(labelText: 'Nowe hasło', filled: true, fillColor: panel, border: OutlineInputBorder())),
        const SizedBox(height: 12),
        TextField(controller: confirm, obscureText: true, decoration: const InputDecoration(labelText: 'Powtórz hasło', filled: true, fillColor: panel, border: OutlineInputBorder())),
        if (message != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(message!, style: const TextStyle(color: Colors.orangeAccent))),
        const SizedBox(height: 18),
        SizedBox(width: double.infinity, child: ElevatedButton(
          onPressed: busy ? null : savePassword,
          style: ElevatedButton.styleFrom(backgroundColor: red, foregroundColor: Colors.white, padding: const EdgeInsets.symmetric(vertical: 14)),
          child: Text(busy ? 'ZAPISYWANIE…' : 'USTAW HASŁO'),
        )),
      ]),
    ))),
  );
}

class LoginPage extends StatefulWidget {
  const LoginPage({super.key});
  @override
  State<LoginPage> createState() => _LoginPageState();
}
class _LoginPageState extends State<LoginPage> {
  final email = TextEditingController();
  final password = TextEditingController();
  bool busy = false;
  String? message;
  Future<void> signIn() async {
    setState(() { busy = true; message = null; });
    try {
      await Supabase.instance.client.auth.signInWithPassword(
        email: email.text.trim(), password: password.text,
      );
    } on AuthException catch (e) {
      setState(() => message = e.message);
    } catch (_) {
      setState(() => message = 'Nie udało się zalogować. Spróbuj ponownie.');
    } finally { if (mounted) setState(() => busy = false); }
  }
  Future<void> resetPassword() async {
    final address = email.text.trim();
    if (address.isEmpty) { setState(() => message = 'Wpisz adres e-mail.'); return; }
    try {
      await Supabase.instance.client.auth.resetPasswordForEmail(
        address, redirectTo: 'pl.bttsduble://login-callback/',
      );
      setState(() => message = 'Wysłaliśmy wiadomość do ustawienia nowego hasła.');
    } on AuthException catch (e) { setState(() => message = e.message); }
  }
  @override
  void dispose() { email.dispose(); password.dispose(); super.dispose(); }
  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: bg,
    body: SafeArea(child: Center(child: SingleChildScrollView(
      padding: const EdgeInsets.all(24),
      child: Column(mainAxisAlignment: MainAxisAlignment.center, children: [
        const Text('🐂', style: TextStyle(fontSize: 58)),
        const SizedBox(height: 8),
        const Text('BTTS DUBLE', style: TextStyle(color: red, fontSize: 26, fontWeight: FontWeight.w900, letterSpacing: 1.5)),
        const SizedBox(height: 8),
        const Text('Prywatny dostęp tylko na zaproszenie', style: TextStyle(color: Colors.white60)),
        const SizedBox(height: 28),
        TextField(controller: email, keyboardType: TextInputType.emailAddress,
          decoration: const InputDecoration(labelText: 'E-mail', filled: true, fillColor: panel, border: OutlineInputBorder())),
        const SizedBox(height: 12),
        TextField(controller: password, obscureText: true,
          decoration: const InputDecoration(labelText: 'Hasło', filled: true, fillColor: panel, border: OutlineInputBorder()),
          onSubmitted: (_) => busy ? null : signIn()),
        if (message != null) Padding(padding: const EdgeInsets.only(top: 12), child: Text(message!, style: const TextStyle(color: Colors.orangeAccent))),
        const SizedBox(height: 18),
        SizedBox(width: double.infinity, child: ElevatedButton(
          onPressed: busy ? null : signIn,
          style: ElevatedButton.styleFrom(backgroundColor: red, foregroundColor: Colors.white, padding: const EdgeInsets.symmetric(vertical: 14)),
          child: Text(busy ? 'LOGOWANIE…' : 'ZALOGUJ SIĘ'))),
        TextButton(onPressed: resetPassword, child: const Text('Nie pamiętam hasła', style: TextStyle(color: Colors.white70))),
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
  List<Map<String, dynamic>> get doubles => (feed['doubles'] as List? ?? []).whereType<Map>().map((e) => Map<String,dynamic>.from(e)).toList();
  String get today => feed['today']?.toString() ?? DateTime.now().toIso8601String().substring(0,10);

  @override
  void initState() { super.initState(); refresh(); }

  Future<void> inviteFriend() async {
    final controller = TextEditingController();
    final address = await showDialog<String>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        backgroundColor: panel,
        title: const Text('ZAPROŚ ZNAJOMEGO'),
        content: TextField(
          controller: controller,
          keyboardType: TextInputType.emailAddress,
          decoration: const InputDecoration(labelText: 'Adres e-mail'),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(dialogContext), child: const Text('ANULUJ')),
          ElevatedButton(
            onPressed: () => Navigator.pop(dialogContext, controller.text.trim()),
            style: ElevatedButton.styleFrom(backgroundColor: red, foregroundColor: Colors.white),
            child: const Text('WYŚLIJ ZAPROSZENIE'),
          ),
        ],
      ),
    );
    controller.dispose();
    if (address == null || address.isEmpty) return;
    try {
      await Supabase.instance.client.functions.invoke('invite-user', body: {'email': address});
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Zaproszenie zostało wysłane.')),
      );
    } on FunctionException catch (e) {
      final detail = e.details?.toString() ?? e.reasonPhrase ?? 'Brak dostępu';
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Nie udało się zaprosić: $detail')),
      );
    } catch (_) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Nie udało się wysłać zaproszenia.')),
      );
    }
  }

  Future<void> refresh() async {
    setState(() { loading = true; error = null; });
    try {
      final row = await Supabase.instance.client
          .from('mobile_feed').select('payload').eq('id', 1).single()
          .timeout(const Duration(seconds: 15));
      final decoded = row['payload'];
      if (decoded is! Map<String,dynamic>) throw Exception('Nieprawidłowy format danych');
      if (!mounted) return;
      setState(() { feed = decoded; loading = false; });
    } catch (e) {
      if (!mounted) return;
      setState(() { error = 'Nie udało się pobrać danych. Sprawdź internet i spróbuj ponownie.'; loading = false; });
    }
  }

  @override
  Widget build(BuildContext context) {
    final titles = ['DZISIEJSZE DUBLE', 'ANALIZA MECZÓW', 'HISTORIA', 'POWIADOMIENIA'];
    return Scaffold(
      appBar: AppBar(
        titleSpacing: 18,
        title: const Row(children: [
          Text('🐂', style: TextStyle(fontSize: 27)),
          SizedBox(width: 8),
          Text('BTTS', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: 1.5)),
          SizedBox(width: 5),
          Text('DUBLE', style: TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1.5)),
        ]),
        actions: [
          IconButton(onPressed: loading ? null : refresh, icon: const Icon(Icons.refresh, color: red), tooltip: 'Odśwież'),
          IconButton(onPressed: inviteFriend, icon: const Icon(Icons.person_add_alt_1, color: red), tooltip: 'Zaproś znajomego'),
          IconButton(onPressed: () => Supabase.instance.client.auth.signOut(), icon: const Icon(Icons.logout), tooltip: 'Wyloguj'),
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
              Text(titles[tab], style: const TextStyle(color: red, fontSize: 11, fontWeight: FontWeight.w900, letterSpacing: 2)),
              const SizedBox(height: 5),
              const Text('BTTS DUBLE', style: TextStyle(fontSize: 24, fontWeight: FontWeight.w900, letterSpacing: 1)),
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
        ],
      ),
    );
  }

  Widget _page() {
    if (error != null && feed.isEmpty) return _message(Icons.cloud_off, error!, 'PONÓW PRÓBĘ', refresh);
    if (loading && feed.isEmpty) return const Center(child: CircularProgressIndicator(color: red));
    switch (tab) {
      case 0:
        final todays = doubles.where((d) => d['date'] == today).toList();
        return _list(todays, empty: 'Na dziś nie ma jeszcze opublikowanych dubli.');
      case 1:
        final todays = doubles.where((d) => d['date'] == today).toList();
        if (todays.isEmpty) return _message(Icons.query_stats, 'Analizy pojawią się po opublikowaniu dubli.', null, null);
        return ListView(padding: const EdgeInsets.fromLTRB(16, 5, 16, 20), children: [
          for (final d in todays) ...[
            _doubleCard(d, analysis: true),
            const SizedBox(height: 12),
          ]
        ]);
      case 2:
        final past = doubles.where((d) => d['date'] != today).toList();
        return _list(past, empty: 'Historia rozliczonych dubli pojawi się tutaj.');
      default:
        return _message(Icons.notifications_active_outlined,
          'Powiadomienia push będą kolejnym etapem. Na razie możesz odświeżać aplikację przyciskiem u góry.',
          'ODŚWIEŻ DANE', refresh);
    }
  }

  Widget _list(List<Map<String,dynamic>> items, {required String empty}) {
    if (items.isEmpty) return _message(Icons.sports_soccer, empty, 'ODŚWIEŻ', refresh);
    return RefreshIndicator(
      color: red,
      onRefresh: refresh,
      child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 22), children: [
        for (final d in items) ...[_doubleCard(d), const SizedBox(height: 12)]
      ]),
    );
  }

  Widget _doubleCard(Map<String,dynamic> d, {bool analysis = false}) {
    final legs = (d['legs'] as List? ?? []).whereType<Map>().map((e) => Map<String,dynamic>.from(e)).toList();
    final status = d['status'] == 'settled' ? 'ROZLICZONY' : 'OCZEKUJE';
    return Container(
      padding: const EdgeInsets.all(15),
      decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(16), border: Border.all(color: Colors.white12)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Text('DUBEL #${d['number'] ?? '?'}', style: const TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1)),
          const Spacer(),
          Text(status, style: TextStyle(fontSize: 10, fontWeight: FontWeight.w900, color: d['status'] == 'settled' ? Colors.greenAccent : Colors.orangeAccent)),
        ]),
        const SizedBox(height: 12),
        for (var i=0; i<legs.length; i++) ...[
          _leg(legs[i], analysis: analysis),
          if (i != legs.length-1) const Divider(height: 20, color: Colors.white12),
        ],
        const Divider(height: 24, color: Colors.white12),
        Row(children: [
          const Text('KURS ŁĄCZNY', style: TextStyle(color: Colors.white60, fontSize: 10, fontWeight: FontWeight.bold)),
          const Spacer(),
          Text(d['combined_odds']?.toString() ?? '—', style: const TextStyle(color: red, fontSize: 22, fontWeight: FontWeight.w900)),
        ]),
      ]),
    );
  }

  Widget _leg(Map<String,dynamic> p, {bool analysis = false}) {
    final kickoff = DateTime.tryParse(p['kickoff']?.toString() ?? '')?.toLocal();
    final time = kickoff == null ? 'Godzina nieznana' : '${kickoff.hour.toString().padLeft(2,'0')}:${kickoff.minute.toString().padLeft(2,'0')}';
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
