import 'package:flutter/material.dart';

void main() => runApp(const BttsDubleApp());

const red = Color(0xFFE32636);
const bg = Color(0xFF090909);
const panel = Color(0xFF171717);

class BttsDubleApp extends StatelessWidget {
  const BttsDubleApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'BTTS DUBLE',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        brightness: Brightness.dark,
        scaffoldBackgroundColor: bg,
        colorScheme: ColorScheme.fromSeed(seedColor: red, brightness: Brightness.dark),
        appBarTheme: const AppBarTheme(backgroundColor: bg, foregroundColor: Colors.white, elevation: 0),
        navigationBarTheme: NavigationBarThemeData(
          backgroundColor: panel,
          indicatorColor: red.withValues(alpha: .22),
          labelTextStyle: WidgetStateProperty.all(const TextStyle(fontSize: 11, fontWeight: FontWeight.w600)),
        ),
      ),
      home: const HomePage(),
    );
  }
}

class HomePage extends StatefulWidget {
  const HomePage({super.key});
  @override
  State<HomePage> createState() => _HomePageState();
}

class _HomePageState extends State<HomePage> {
  int tab = 0;
  static const titles = ['DZISIAJ', 'ANALIZA', 'HISTORIA', 'POWIADOMIENIA'];

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        titleSpacing: 18,
        title: Row(children: [
          const Text('🐂', style: TextStyle(fontSize: 27)),
          const SizedBox(width: 8),
          const Text('BTTS', style: TextStyle(fontWeight: FontWeight.w900, letterSpacing: 1.5)),
          const SizedBox(width: 5),
          Text('DUBLE', style: TextStyle(color: red, fontWeight: FontWeight.w900, letterSpacing: 1.5)),
        ]),
        actions: [IconButton(onPressed: () {}, icon: const Icon(Icons.refresh, color: red), tooltip: 'Odśwież')],
      ),
      body: SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(18, 8, 18, 18),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(vertical: 22, horizontal: 18),
              decoration: BoxDecoration(
                gradient: const LinearGradient(colors: [Color(0xFF26090D), Color(0xFF111111)], begin: Alignment.topLeft, end: Alignment.bottomRight),
                border: Border.all(color: red.withValues(alpha: .65)),
                borderRadius: BorderRadius.circular(18),
              ),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(titles[tab], style: const TextStyle(fontSize: 12, color: red, fontWeight: FontWeight.w900, letterSpacing: 2)),
                const SizedBox(height: 8),
                const Text('🐂  BTTS DUBLE', style: TextStyle(fontSize: 25, fontWeight: FontWeight.w900)),
                const SizedBox(height: 5),
                const Text('Tylko sprawdzone informacje z Twojego bota', style: TextStyle(color: Colors.white70, fontSize: 12)),
              ]),
            ),
            const SizedBox(height: 18),
            Expanded(child: _content()),
          ]),
        ),
      ),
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

  Widget _content() {
    const descriptions = [
      ['DZISIEJSZE DUBLE', 'Po podłączeniu aplikacji do bota pojawią się tutaj aktualne duble.'],
      ['ANALIZA MECZÓW', 'Szczegóły analizy będą pobierane bezpośrednio z silnika BTTS.'],
      ['HISTORIA', 'Tutaj zobaczysz rozliczone duble: wygrane, przegrane i oczekujące.'],
      ['POWIADOMIENIA', 'W tym miejscu pojawią się komunikaty o nowych typach i rozliczeniach.'],
    ];
    return Center(
      child: Container(
        width: double.infinity,
        padding: const EdgeInsets.all(22),
        decoration: BoxDecoration(color: panel, borderRadius: BorderRadius.circular(16), border: Border.all(color: Colors.white10)),
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          const Icon(Icons.cloud_download_outlined, size: 38, color: red),
          const SizedBox(height: 14),
          Text(descriptions[tab][0], style: const TextStyle(fontWeight: FontWeight.w900, letterSpacing: 1.2)),
          const SizedBox(height: 9),
          Text(descriptions[tab][1], textAlign: TextAlign.center, style: const TextStyle(color: Colors.white70, height: 1.5)),
          const SizedBox(height: 14),
          const Text('WERSJA STARTOWA — BEZ TESTOWYCH TYPÓW', textAlign: TextAlign.center, style: TextStyle(color: red, fontSize: 10, fontWeight: FontWeight.bold, letterSpacing: .7)),
        ]),
      ),
    );
  }
}
