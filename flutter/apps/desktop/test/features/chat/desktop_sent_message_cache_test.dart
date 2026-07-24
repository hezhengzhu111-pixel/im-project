import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:im_core/core.dart';
import 'package:im_desktop/features/chat/data/desktop_sent_message_cache.dart';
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

void main() {
  test('sent cache is encrypted, persistent, and account isolated', () async {
    final directory = await Directory.systemTemp.createTemp('im_sent_cache_');
    final path = '${directory.path}${Platform.pathSeparator}sent.db';
    final storage = _MemorySecureStorage();
    final accountA = DesktopSentMessageCache(
      accountId: 'alice',
      secureStorage: storage,
      databasePath: path,
    );

    await accountA.put(
      clientMessageId: 'client-1',
      plaintext: 'highly-sensitive-plaintext',
      e2eeSessionId: 'p_alice_bob',
      serverMessageId: 'server-1',
    );
    expect(
      await accountA.getPlaintextByClientId('client-1'),
      'highly-sensitive-plaintext',
    );
    await accountA.dispose();

    final database = sqlite3.open(path, mode: OpenMode.readOnly);
    final row = database.select(
      'SELECT account_hash, session_hash, payload FROM sent_message_cache',
    ).first;
    expect(row['account_hash'], isNot('alice'));
    expect(row['session_hash'], isNot('p_alice_bob'));
    expect(
      row['payload'] as String,
      isNot(contains('highly-sensitive-plaintext')),
    );
    database.dispose();

    final restoredA = DesktopSentMessageCache(
      accountId: 'alice',
      secureStorage: storage,
      databasePath: path,
    );
    final accountB = DesktopSentMessageCache(
      accountId: 'bob',
      secureStorage: storage,
      databasePath: path,
    );
    expect(
      await restoredA.getPlaintextByServerId('server-1'),
      'highly-sensitive-plaintext',
    );
    expect(await accountB.getPlaintextByClientId('client-1'), isNull);

    await restoredA.dispose();
    await accountB.dispose();
    await directory.delete(recursive: true);
  });
}
