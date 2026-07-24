import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:im_core_flutter/im_core_flutter.dart';
import 'package:im_shared_features/auth.dart';
import 'package:im_shared_features/chat.dart' show OutboxPort;
import '../../../core/network/network_status_provider.dart';
import 'web_outbox_port.dart';

/// The sole Web outbox composition used by the production [ChatNotifier].
final webOutboxPortProvider = Provider<OutboxPort>((ref) {
  final accountId = ref.watch(currentUserIdProvider);
  if (accountId == null || accountId.isEmpty) {
    throw StateError('Web outbox requires an authenticated account');
  }
  final outbox = WebOutboxPort(
    accountId: accountId,
    storage: ref.watch(secureStorageProvider),
    isOnline: () => ref.read(networkStatusProvider).isOnline,
  );
  outbox.initialize();
  ref.onDispose(() {
    outbox.dispose();
  });
  return outbox;
});
