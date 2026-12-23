//! Lecture du texte affiché à l'écran, entièrement en local, avec la reconnaissance de texte intégrée à Windows
//! (Windows.Media.Ocr) : aucun téléchargement, aucune image ni aucun texte envoyé au serveur. Sert au bouclier
//! anti-arnaque, qui ne remonte qu'une courte phrase suspecte en cas d'alerte.
use image::{imageops::FilterType, DynamicImage, RgbaImage};
use windows::Graphics::Imaging::{BitmapPixelFormat, SoftwareBitmap};
use windows::Media::Ocr::OcrEngine;
use windows::Storage::Streams::DataWriter;
use windows::Win32::Foundation::RECT;
use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowRect, IsIconic};

/// Capture de la fenêtre au premier plan (zone de l'écran qu'elle occupe).
fn capture_foreground() -> Option<RgbaImage> {
    let mut r = RECT::default();
    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.is_invalid() || IsIconic(hwnd).as_bool() || GetWindowRect(hwnd, &mut r).is_err() {
            return None;
        }
    }
    let (cx, cy) = ((r.left + r.right) / 2, (r.top + r.bottom) / 2);
    let mon = xcap::Monitor::from_point(cx, cy).ok()?;
    let (mx, my, mw, mh) = (mon.x().ok()?, mon.y().ok()?, mon.width().ok()? as i32, mon.height().ok()? as i32);
    let left = (r.left - mx).clamp(0, mw);
    let top = (r.top - my).clamp(0, mh);
    let right = (r.right - mx).clamp(0, mw);
    let bottom = (r.bottom - my).clamp(0, mh);
    if right - left < 200 || bottom - top < 150 {
        return None;
    }
    mon.capture_region(left as u32, top as u32, (right - left) as u32, (bottom - top) as u32).ok()
}

fn recognize(img: RgbaImage) -> windows::core::Result<String> {
    let engine = OcrEngine::TryCreateFromUserProfileLanguages()?;
    let max = OcrEngine::MaxImageDimension()?;
    let mut img = DynamicImage::ImageRgba8(img);
    if img.width() > max || img.height() > max {
        img = img.resize(max, max, FilterType::Triangle);
    }
    let rgba = img.to_rgba8();
    let (w, h) = rgba.dimensions();
    let mut bgra = rgba.into_raw();
    for px in bgra.chunks_exact_mut(4) {
        px.swap(0, 2);
        px[3] = 255;
    }
    let writer = DataWriter::new()?;
    writer.WriteBytes(&bgra)?;
    let bitmap = SoftwareBitmap::CreateCopyFromBuffer(&writer.DetachBuffer()?, BitmapPixelFormat::Bgra8, w as i32, h as i32)?;
    let result = engine.RecognizeAsync(&bitmap)?.join()?;
    let mut text = String::new();
    for line in result.Lines()? {
        text.push_str(&line.Text()?.to_string_lossy());
        text.push('\n');
    }
    Ok(text)
}

/// Texte lisible dans la fenêtre au premier plan, ou None si la capture ou la reconnaissance échoue.
pub fn foreground_text() -> Option<String> {
    let img = capture_foreground()?;
    recognize(img).map_err(|e| log::debug!("OCR indisponible : {e}")).ok()
}

#[cfg(test)]
mod tests {
    /// Lit une image de test (HELPME_OCR_SAMPLE=chemin.png) : `cargo test ocr_sample -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn ocr_sample() {
        let path = std::env::var("HELPME_OCR_SAMPLE").expect("HELPME_OCR_SAMPLE");
        let img = image::open(path).unwrap().to_rgba8();
        let text = super::recognize(img).unwrap();
        println!("--- texte lu ---\n{text}");
        println!("--- verdict : {:?}", crate::guard::scam_in_text(&text));
    }
}
