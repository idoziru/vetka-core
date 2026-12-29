// SPDX-License-Identifier: GPL-3.0-or-later
//! vetka-asr — отдельная программа расшифровки голоса на TinyASR (GPL-3.0-or-later). Бот vetka (MIT) запускает её
//! процессом на один файл и читает ответ со стандартного вывода; общего кода и памяти у них нет.
//!
//!   vetka-asr ПАПКА_МОДЕЛИ [ПОТОКИ] [ЗАМЕР_СЕКУНД] < голосовое.ogg
//!
//! Вход — голосовое Telegram (Ogg Opus) со стандартного ввода: доступ к папке с голосовыми программе не нужен. Выход — одна строка JSON: text, audio_s (секунд звука), took_s (секунд работы),
//! rss_mb (пик памяти, только Linux). ЗАМЕР_СЕКУНД повторяет звук, пока его не наберётся столько: замер скорости.
//! Ошибка — код выхода 2 и одно слово в stderr, без содержимого. Сети и записи на диск нет.

use std::io::{Cursor, Read};
use std::os::raw::{c_int, c_uchar};
use std::time::Instant;

const RATE: usize = 16_000;
const MAX_INPUT: u64 = 64 << 20; // Telegram отдаёт ботам файлы до 20 МБ
const MAX_FRAME: usize = RATE * 120 / 1000; // самый длинный пакет Opus — 120 мс

#[repr(C)]
struct OpusDecoder {
    _private: [u8; 0],
}

unsafe extern "C" {
    fn opus_decoder_create(fs: i32, channels: c_int, error: *mut c_int) -> *mut OpusDecoder;
    fn opus_decode_float(st: *mut OpusDecoder, data: *const c_uchar, len: i32, pcm: *mut f32, frame_size: c_int, fec: c_int) -> c_int;
    fn opus_decoder_destroy(st: *mut OpusDecoder);
}

struct Decoder(*mut OpusDecoder);

impl Decoder {
    /// Моно 16 кГц: стерео и частоту приводит сам libopus.
    fn new() -> Result<Decoder, &'static str> {
        let mut err: c_int = 0;
        // SAFETY: частота и число каналов — из разрешённых libopus; указатель проверяется ниже
        let p = unsafe { opus_decoder_create(RATE as i32, 1, &mut err) };
        if p.is_null() || err != 0 { Err("decoder") } else { Ok(Decoder(p)) }
    }

    fn decode(&mut self, packet: &[u8], pcm: &mut [f32; MAX_FRAME]) -> Option<usize> {
        if packet.is_empty() {
            return None; // пустой пакет для libopus — «потеря», а не звук
        }
        let len = i32::try_from(packet.len()).ok()?;
        // SAFETY: длины буферов переданы как есть, канал один: libopus пишет не больше MAX_FRAME отсчётов
        let n = unsafe { opus_decode_float(self.0, packet.as_ptr(), len, pcm.as_mut_ptr(), MAX_FRAME as c_int, 0) };
        usize::try_from(n).ok().filter(|n| (1..=MAX_FRAME).contains(n))
    }
}

impl Drop for Decoder {
    fn drop(&mut self) {
        // SAFETY: указатель создан opus_decoder_create и освобождается один раз
        unsafe { opus_decoder_destroy(self.0) }
    }
}

/// Разбирает Ogg Opus и отдаёт звук кусками: весь звук разом в памяти не лежит. Возвращает число отсчётов.
fn read_opus(file: &[u8], mut sink: impl FnMut(&[f32])) -> Result<usize, &'static str> {
    let mut ogg = ogg::PacketReader::new(Cursor::new(file));
    let head = ogg.read_packet().map_err(|_| "ogg")?.ok_or("empty_file")?;
    if head.data.len() < 19 || !head.data.starts_with(b"OpusHead") {
        return Err("not_opus");
    }
    let serial = head.stream_serial();
    let mut skip = u16::from_le_bytes([head.data[10], head.data[11]]) as usize * RATE / 48_000;
    let (mut dec, mut pcm) = (Decoder::new()?, [0f32; MAX_FRAME]);
    let (mut total, mut bad, mut tags) = (0usize, 0usize, true);
    loop {
        let packet = match ogg.read_packet() {
            Ok(Some(p)) => p,
            Ok(None) => break,
            Err(_) if total > 0 => return Err("cut"), // оборван на середине: половину за целое не выдаём
            Err(_) => return Err("ogg"),
        };
        if packet.stream_serial() != serial {
            continue;
        }
        if std::mem::take(&mut tags) {
            continue; // второй пакет — OpusTags
        }
        let Some(n) = dec.decode(&packet.data, &mut pcm) else {
            bad += 1;
            continue;
        };
        let from = skip.min(n);
        skip -= from;
        total += n - from;
        sink(&pcm[from..n]);
    }
    if total == 0 {
        return Err("no_audio");
    }
    if bad * 10 * RATE / 50 > total {
        return Err("broken"); // не прочиталось больше десятой части пакетов
    }
    Ok(total)
}

fn json(text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 2);
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            c if (c as u32) < 0x20 => out.push(' '),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn peak_mb() -> f64 {
    let status = std::fs::read_to_string("/proc/self/status").unwrap_or_default();
    let kb = status.lines().find_map(|l| l.strip_prefix("VmHWM:")?.trim().strip_suffix("kB")?.trim().parse::<f64>().ok());
    kb.unwrap_or(0.0) / 1024.0
}

fn run() -> Result<String, &'static str> {
    let args: Vec<String> = std::env::args().collect();
    let dir = args.get(1).ok_or("usage")?;
    let threads: usize = args.get(2).map_or(Ok(1), |v| v.parse()).map_err(|_| "usage")?;
    let bench: usize = args.get(3).map_or(Ok(0), |v| v.parse()).map_err(|_| "usage")?;
    let started = Instant::now();
    let mut file = Vec::new();
    std::io::stdin().lock().take(MAX_INPUT).read_to_end(&mut file).map_err(|_| "read")?;
    let dir = std::path::Path::new(dir);
    let mut models = tinyasr::Models::load_file(dir.join("en-ru-uk.tzf"), dir.join("silero_vad.onnx")).map_err(|_| "model")?;
    models.set_threads(threads.clamp(1, 8));
    let mut tr = tinyasr::Transcription::new(&models, "ru", tinyasr::DEFAULT_BEAM).map_err(|_| "language")?;
    let mut text = String::new();
    let mut total = 0usize;
    loop {
        let mut buf: Vec<f32> = Vec::with_capacity(RATE * 11);
        total += read_opus(&file, |pcm| {
            buf.extend_from_slice(pcm);
            if buf.len() >= RATE * 10 {
                tr.push(&buf);
                buf.clear();
                words(&mut tr, &mut text);
            }
        })?;
        tr.push(&buf);
        if total >= bench * RATE {
            break;
        }
    }
    tr.finish();
    words(&mut tr, &mut text);
    Ok(format!("{{\"text\":{},\"audio_s\":{:.2},\"took_s\":{:.2},\"rss_mb\":{:.0}}}", json(&text), total as f64 / RATE as f64,
               started.elapsed().as_secs_f64(), peak_mb()))
}

fn words(tr: &mut tinyasr::Transcription, text: &mut String) {
    while let Some(piece) = tr.next() {
        for w in piece {
            if !w.join && !text.is_empty() {
                text.push(' ');
            }
            text.push_str(&w.text);
        }
    }
}

fn main() {
    match run() {
        Ok(line) => println!("{line}"),
        Err(code) => {
            eprintln!("{code}");
            std::process::exit(2);
        }
    }
}
