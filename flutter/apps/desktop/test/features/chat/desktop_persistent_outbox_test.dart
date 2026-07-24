import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:im_core/core.dart';
import 'package:im_desktop/features/chat/data/desktop_persistent_outbox.dart';
import 'package:im_shared_features/chat.dart';
import 'package:sqlite3/sqlite3.dart';

class _MemorySecureStorage implements SecureStoragePort {
  final values = <String, String>{};

  @override
  Future<bool> containsKey(String key) async => values.containsKey(key);

  @override
  Future<void> delete(String key) async => values.remove(key);

  @override
  Future<void> deleteAll() async => values.clear();

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async => values[key] = value;
}

OutboxMessage _outboxMessage(int index, {int maxRetries = 5}) {
  return OutboxMessage(
    id: 'client-$index',
    sessionKey: 'u1_u2',
    receiverId: 'u2',
    content: 'sensitive-message-$index',
    messageType: 'TEXT',
    clientMessageId: 'client-$index',
    maxRetries: maxRetries,
    createdAt: DateTime.utc(2026, 1, 1, 0, 0, index).toIso8601String(),
  );
}

Message _serverMessage(OutboxMessage message) {
  return Message(
    id: 'server-${message.clientMessageId}',
    senderId: 'u1',
    receiverId: 'u2',
    isGroupChat: false,
    messageType: message.messageType,
    content: message.content,
    sendTime: DateTime.now().toUtc().toIso8601String(),
    status: 'SENT',
    clientMessageId: message.clientMessageId,
  );
}

void main() {
  group('DesktopPersistentOutbox', () {
    late Directory temporaryDirectory;
    late String databasePath;
    late _MemorySecureStorage secureStorage;

    setUp(() async {
      temporaryDirectory = await Directory.systemTemp.createTemp('im_outbox_');
      databasePath = '${temporaryDirectory.path}${Platform.pathSeparator}db';
      secureStorage = _MemorySecureStorage();
    });

    tearDown(() async {
      await temporaryDirectory.delete(recursive: true);
    });

    test('persists 20 messages, enforces uniqueness, and isolates accounts',
        () async {
      final first = DesktopPersistentOutbox(
        accountId: 'account-a',
        secureStorage: secureStorage,
        databasePath: databasePath,
        isOnline: () => false,
      );

      await Future.wait(
        List.generate(20, (index) => first.enqueue(_outboxMessage(index))),
      );
      await first.enqueue(_outboxMessage(0));
      expect(await first.getPendingCount(), 20);
      await first.dispose();

      final database = sqlite3.open(databasePath, mode: OpenMode.readOnly);
      final row = database.select(
        'SELECT account_hash, payload FROM outbox_messages LIMIT 1',
      ).first;
      expect(row['account_hash'], isNot('account-a'));
      expect(row['payload'] as String, isNot(contains('sensitive-message')));
      database.dispose();

      final restored = DesktopPersistentOutbox(
        accountId: 'account-a',
        secureStorage: secureStorage,
        databasePath: databasePath,
        isOnline: () => false,
      );
      final otherAccount = DesktopPersistentOutbox(
        accountId: 'account-b',
        secureStorage: secureStorage,
        databasePath: databasePath,
        isOnline: () => false,
      );

      expect(await restored.getPendingCount(), 20);
      expect(await otherAccount.getPendingCount(), 0);

      await restored.dispose();
      await otherAccount.dispose();
    });

    test('survives restart and keeps retrying beyond legacy maxRetries',
        () async {
      final first = DesktopPersistentOutbox(
        accountId: 'account-a',
        secureStorage: secureStorage,
        databasePath: databasePath,
        isOnline: () => true,
        retryDelay: (_) => const Duration(days: 1),
      );
      await first.enqueue(_outboxMessage(1, maxRetries: 1));
      var attempts = 0;
      await first.retryAllFailed((message) async {
        attempts++;
        throw TimeoutException('temporary outage');
      });
      expect(attempts, 1);
      expect(await first.getFailedCount(), 1);
      await first.dispose();

      final restored = DesktopPersistentOutbox(
        accountId: 'account-a',
        secureStorage: secureStorage,
        databasePath: databasePath,
        isOnline: () => true,
        retryDelay: (_) => Duration.zero,
      );
      final deliveredIds = <String>{};
      await restored.retryAllFailed((message) async {
        attempts++;
        deliveredIds.add(message.clientMessageId);
        return _serverMessage(message);
      });

      expect(attempts, 2);
      expect(deliveredIds, {'client-1'});
      expect(await restored.getPendingCount(), 0);
      expect(await restored.getFailedCount(), 0);
      await restored.dispose();
    });
  });
}
