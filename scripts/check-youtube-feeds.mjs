const SUPABASE_URL = "https://xakztrgycmlisstxvgmf.supabase.co";
const SECRET_KEY = process.env.SUPABASE_SECRET_KEY;

if (!SECRET_KEY) {
  throw new Error("Missing GitHub Actions secret: SUPABASE_SECRET_KEY");
}

const headers = {
  apikey: SECRET_KEY,
  Authorization: `Bearer ${SECRET_KEY}`,
  "Content-Type": "application/json",
};

async function supabase(path, options = {}) {
  const response = await fetch(`${SUPABASE_URL}/rest/v1/${path}`, {
    ...options,
    headers: { ...headers, ...(options.headers || {}) },
  });
  if (!response.ok) {
    const body = await response.text();
    throw new Error(`Supabase API ${response.status}: ${body.slice(0, 500)}`);
  }
  return response.status === 204 ? null : response.json().catch(() => null);
}

function decodeXml(value) {
  return value
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
    .replace(/&#x([\da-f]+);/gi, (_, n) => String.fromCodePoint(parseInt(n, 16)));
}

function tag(entry, name) {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = entry.match(new RegExp(`<${escaped}[^>]*>([\\s\\S]*?)</${escaped}>`));
  return match ? decodeXml(match[1].trim()) : null;
}

function parseFeed(xml, investor) {
  const entries = xml.match(/<entry(?:\s[^>]*)?>[\s\S]*?<\/entry>/g) || [];
  return entries.map((entry) => {
    const videoId = tag(entry, "yt:videoId");
    const title = tag(entry, "title");
    const publishedAt = tag(entry, "published");
    const link = entry.match(/<link[^>]+href="([^"]+)"/);
    if (!videoId || !title || !publishedAt || !link) return null;
    return {
      investor_id: investor.id,
      youtube_video_id: videoId,
      title,
      published_at: new Date(publishedAt).toISOString(),
      video_url: link[1],
      ingestion_status: "discovered",
    };
  }).filter(Boolean);
}

function matchesTitleRule(investor, video) {
  const requiredPhraseByInvestor = {
    "林睿閎｜請支援輸贏": "請支援輸贏",
    "游庭皓｜財經皓角": "早晨財經速解讀",
  };
  const requiredPhrase = requiredPhraseByInvestor[investor.display_name];
  return !requiredPhrase || video.title.includes(requiredPhrase);
}

async function main() {
  const investors = await supabase(
    "investors?select=id,display_name,channel_id&is_active=eq.true&order=display_name"
  );

  if (!investors?.length) throw new Error("No active investors found in Supabase.");

  let totalSeen = 0;
  let totalMatched = 0;

  for (const investor of investors) {
    if (!investor.channel_id) {
      throw new Error(`Missing YouTube channel ID for ${investor.display_name}`);
    }

    const feedUrl = `https://www.youtube.com/feeds/videos.xml?channel_id=${encodeURIComponent(investor.channel_id)}`;
    const response = await fetch(feedUrl, {
      headers: { "User-Agent": "InvestorViewTracker/1.0 (+https://github.com/osborn-nnm/investor-view-tracker)" },
      signal: AbortSignal.timeout(20000),
    });

    if (!response.ok) {
      throw new Error(`YouTube feed failed for ${investor.display_name}: HTTP ${response.status}`);
    }

    const xml = await response.text();
    const videos = parseFeed(xml, investor);
    if (!videos.length) {
      throw new Error(`No valid video entries parsed for ${investor.display_name}; feed may have changed.`);
    }

    const matchedVideos = videos.filter((video) => matchesTitleRule(investor, video));
    totalSeen += videos.length;
    totalMatched += matchedVideos.length;

    if (matchedVideos.length) {
      await supabase("videos?on_conflict=youtube_video_id", {
        method: "POST",
        headers: { Prefer: "resolution=ignore-duplicates,return=minimal" },
        body: JSON.stringify(matchedVideos),
      });
    }

    const ruleDescription = matchedVideos.length === videos.length
      ? "no title filter"
      : `title filter matched ${matchedVideos.length}/${videos.length}`;
    console.log(`[${investor.display_name}] checked ${videos.length} recent uploads; ${ruleDescription}.`);
  }

  console.log(`Completed. Feeds checked: ${investors.length}; entries seen: ${totalSeen}; entries matching title rules: ${totalMatched}.`);
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
