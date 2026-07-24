import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:im_l10n/im_l10n.dart';
import 'package:im_shared_features/chat.dart';
import 'package:im_shared_features/core.dart';

import '../helpers/fakes.dart';

class _NetworkDataSource implements NetworkStatusDataSource {
  @override
  bool get isNavigatorOnline => true;

  @override
  Stream<void> get onOffline => const Stream.empty();

  @override
  Stream<void> get onOnline => const Stream.empty();

  @override
  Future<bool> checkServerReachable(String url) async => true;
}

void main() {
  Widget buildInput() {
    return ProviderScope(
      overrides: [
        chatStateProvider.overrideWith(
          (ref) => ChatNotifier(
            MessageApi(FakeHttpClientPort()),
            MessagePipeline(),
            FakeWsClient(),
            () => 'user-1',
          ),
        ),
        networkStatusProvider.overrideWith(
          (ref) => NetworkStatusNotifier(dataSource: _NetworkDataSource()),
        ),
      ],
      child: MaterialApp(
        locale: const Locale('en'),
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        supportedLocales: AppLocalizations.supportedLocales,
        home: Scaffold(
          body: MessageInput(
            onSend: (_, __) {},
            onSendImage: (_) {},
            onSendFile: (_) {},
            onSendVoice: (_) {},
          ),
        ),
      ),
    );
  }

  testWidgets('production input exposes send and attachment semantics',
      (tester) async {
    await tester.pumpWidget(buildInput());
    await tester.pumpAndSettle();

    expect(find.bySemanticsLabel('Send message'), findsOneWidget);
    expect(find.bySemanticsLabel('Add attachment'), findsOneWidget);
  });

  testWidgets('unfinished voice capability remains visibly disabled',
      (tester) async {
    await tester.pumpWidget(buildInput());
    await tester.pumpAndSettle();

    expect(find.bySemanticsLabel('Voice input'), findsOneWidget);
    final button = tester.widget<IconButton>(
      find.widgetWithIcon(IconButton, Icons.mic),
    );
    expect(button.onPressed, isNull);
  });
}
