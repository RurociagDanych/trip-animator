/** Full-bleed photo overlay for the cinematic stop card style. */
import { type ActivePhotoDisplay, type MatchedPhoto } from "../../../lib/geo/photos";

export function CinematicPhotoStop({
  activePhoto,
  matchedPhotos,
}: {
  activePhoto: ActivePhotoDisplay;
  matchedPhotos: readonly MatchedPhoto[];
}) {
  return (
    <div data-testid="cinematic-photo-stop" className="pointer-events-none absolute inset-0 z-50 overflow-hidden">
      {(activePhoto.outgoingPhoto ? [activePhoto.outgoingPhoto, activePhoto.photo] : [activePhoto.photo]).map((photo) => (
        <div key={`${photo.id}:${matchedPhotos.indexOf(photo)}`} className="absolute inset-0 overflow-hidden bg-black" style={{
          opacity: photo === activePhoto.photo ? activePhoto.opacity : 1,
        }}>
          <img aria-hidden="true" alt="" src={photo.src} className="absolute inset-0 h-full w-full scale-110 object-cover blur-2xl" />
          <img src={photo.src} alt={photo.caption ?? "Trip photo stop"} className="absolute inset-0 h-full w-full object-contain" />
        </div>
      ))}
    </div>
  );
}
