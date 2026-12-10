import { useEffect, useState } from "react";
import { fetchImageUrl } from "../api.js";

// Loads a protected image from Django (with the login token) and shows it.
export default function AuthImage({ imageId, alt, path }) {
  const [url, setUrl] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let objectUrl = null;
    let cancelled = false;
    fetchImageUrl(imageId, path)
      .then((u) => { objectUrl = u; if (!cancelled) setUrl(u); })
      .catch(() => !cancelled && setFailed(true));
    // Cleanup: free the memory when the image leaves the screen.
    return () => { cancelled = true; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [imageId, path]);

  if (failed) return <div className="shot__ph">Image file is not available</div>;
  if (!url) return <div className="shot__ph shot__ph--loading" aria-label="Loading image" />;
  return (
    <a href={url} target="_blank" rel="noreferrer">
      <img src={url} alt={alt} />
    </a>
  );
}
