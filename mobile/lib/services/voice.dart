import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_tts/flutter_tts.dart';
import 'package:speech_to_text/speech_recognition_error.dart';
import 'package:speech_to_text/speech_recognition_result.dart';
import 'package:speech_to_text/speech_to_text.dart';

/// The speech plugin keeps one set of status/error callbacks for the whole app, so chat dictation and the meeting
/// listener take turns through this hub instead of overwriting each other.
class SpeechHub {
  static final SpeechToText stt = SpeechToText();
  static bool _ready = false;
  static void Function(String status)? onStatus;
  static void Function(SpeechRecognitionError error)? onError;

  /// Who is using the recognizer right now ('chat' or 'meeting').
  static String? owner;

  static Future<bool> ensureReady() async {
    if (_ready) return true;
    _ready = await stt.initialize(
      onStatus: (s) => onStatus?.call(s),
      onError: (e) => onError?.call(e),
    );
    return _ready;
  }
}

/// Speech in and out (spec §6.7): on-device speech-to-text for voice messages and hands-free mode, device
/// text-to-speech for replies. The microphone only opens on an explicit tap or with hands-free mode switched on,
/// and the UI shows an indicator whenever it is open.
class Voice extends ChangeNotifier {
  final FlutterTts _tts = FlutterTts();
  bool _ttsReady = false;
  bool listening = false;
  bool speaking = false;
  String partial = '';
  Completer<String?>? _current;

  Future<bool> ensureReady() async {
    if (!_ttsReady) {
      _tts.setCompletionHandler(() {
        speaking = false;
        notifyListeners();
      });
      _ttsReady = true;
    }
    return SpeechHub.ensureReady();
  }

  /// Listens for one utterance and returns the final transcript (null if nothing was said, the mic is unavailable
  /// or the meeting listener is using it).
  Future<String?> listenOnce({Duration pauseFor = const Duration(seconds: 3)}) async {
    if (!await ensureReady() || SpeechHub.owner == 'meeting') return null;
    if (listening) await stop();
    SpeechHub.owner = 'chat';
    SpeechHub.onStatus = (status) {
      if ((status == 'done' || status == 'notListening') && listening) _finish(partial);
    };
    SpeechHub.onError = (_) => _finish(partial);
    final done = _current = Completer<String?>();
    partial = '';
    listening = true;
    notifyListeners();
    try {
      await SpeechHub.stt.listen(
        onResult: (SpeechRecognitionResult r) {
          partial = r.recognizedWords;
          notifyListeners();
          if (r.finalResult) _finish(r.recognizedWords);
        },
        listenOptions: SpeechListenOptions(
          partialResults: true,
          listenMode: ListenMode.dictation,
          pauseFor: pauseFor,
          listenFor: const Duration(seconds: 60),
        ),
      );
    } catch (_) {
      _finish(''); // mic permission denied or recognizer busy
    }
    return done.future;
  }

  void _finish(String text) {
    listening = false;
    if (SpeechHub.owner == 'chat') SpeechHub.owner = null;
    notifyListeners();
    final c = _current;
    _current = null;
    if (c != null && !c.isCompleted) c.complete(text.trim().isEmpty ? null : text.trim());
  }

  Future<void> stop() async {
    if (SpeechHub.owner == 'chat') await SpeechHub.stt.stop();
    _finish(partial);
  }

  Future<void> speak(String text) async {
    final plain = text
        .replaceAll(RegExp(r'```[\s\S]*?```'), '')
        .replaceAll(RegExp(r'[*_#>`]+'), '')
        .replaceAllMapped(RegExp(r'\[([^\]]+)\]\([^)]+\)'), (m) => m.group(1)!)
        .trim();
    if (plain.isEmpty) return;
    await ensureReady();
    await _tts.stop();
    speaking = true;
    notifyListeners();
    await _tts.speak(plain.length > 1200 ? '${plain.substring(0, 1200)}…' : plain);
  }

  Future<void> stopSpeaking() async {
    await _tts.stop();
    speaking = false;
    notifyListeners();
  }
}
