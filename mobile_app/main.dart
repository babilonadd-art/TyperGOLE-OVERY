import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';

void main() => runApp(const BttsDubleApp());

const red = Color(0xFFE32636);
const bg = Color(0xFF090909);
const panel = Color(0xFF171717);
const feedUrl = 'https://raw.githubusercontent.com/babilonadd-art/TyperGOLE-OVERY/main/mobile_app/public/btts.json';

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
    home: const Dashboard(),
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

  Future<void> refresh() async {
    setState(() { loading = true; error = null; });
    try {
      final response = await http.get(Uri.parse(feedUrl)).timeout(const Duration(seconds: 15));
      if (response.statusCode != 200) throw Exception('Serwer zwrócił kod ${response.statusCode}');
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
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
        actions: [IconButton(onPressed: loading ? null : refresh, icon: const Icon(Icons.refresh, color: red), tooltip: 'Odśwież')],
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
