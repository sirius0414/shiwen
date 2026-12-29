import { useId } from "react";

export function Brand() {
  return (
    <div className="brand">
      <img src="./mark.svg" width="40" height="40" alt="" />
      <span lang="zh-CN">拾问</span>
      <span lang="en">Shiwen</span>
    </div>
  );
}

export function BookArt() {
  const prefix = useId().replace(/[^a-zA-Z0-9]/g, "");
  const ref = (key: string) => "url(#" + prefix + key + ")";
  return (
    <svg className="book-art" viewBox="0 0 460 320" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id={prefix + "morning"} x1="0" y1="1" x2=".25" y2="0">
          <stop stopColor="#72BEB4" />
          <stop offset="1" stopColor="#C0E9DC" />
        </linearGradient>
        <linearGradient id={prefix + "left"} x1="0" y1="0" x2="1" y2=".3">
          <stop stopColor="#FFFDF5" />
          <stop offset=".8" stopColor="#F7F6EB" />
          <stop offset="1" stopColor="#CFDCD2" />
        </linearGradient>
        <linearGradient id={prefix + "right"} x1="0" x2="1" y1=".3" y2="0">
          <stop stopColor="#ECF0E7" />
          <stop offset=".15" stopColor="#FDFBF1" />
          <stop offset=".82" stopColor="#FFFDF5" />
          <stop offset="1" stopColor="#E3EBDD" />
        </linearGradient>
        <linearGradient id={prefix + "page"} x1=".1" y1="0" x2=".7" y2="1">
          <stop stopColor="#66C7AF" />
          <stop offset="1" stopColor="#17847A" />
        </linearGradient>
        <clipPath id={prefix + "window"}>
          <path d="M91 225v-64a139 139 0 0 1 278 0v64z" />
        </clipPath>
      </defs>
      <g clipPath={ref("window")}>
        <path d="M90 12h280v216H90z" fill={ref("morning")} />
        <circle cx="285" cy="99" r="37" fill="#FFDB8E" />
        <g fill="none" stroke="#FDFCEF" opacity=".74" strokeWidth="1.3">
          <path d="M66 111h68m-13-9h48m119 1h92M154 65h26m-8 6h17m166 48h26" />
          <circle cx="285" cy="99" r="46" strokeDasharray="2 6" />
        </g>
        <path d="M71 159q71-51 133-28t103-2 94-33v126H63z" fill="#74B9AB" />
        <path d="M42 121q55-21 128 19t129 17 101-23v104H42z" fill="#428F85" />
        <path d="M39 144q64-8 118 21t97 12 138-6v89H17z" fill="#256C67" />
        <g fill="none" stroke="#287F77" strokeWidth="2.1" strokeLinecap="round">
          <path d="M173 102q9-2 16 7 6-10 15-10M202 81q6-2 10 4 5-7 12-6" />
        </g>
      </g>
      <g fill="none" stroke="#509C90" strokeWidth="1.2" opacity=".7">
        <path d="M50 225h360M35 236h392M108 253h247M153 284h187" />
        <path d="M62 185v-21m-6 8h13m323-56v-18m-9 9h17M119 49V31m-7 10h14" />
      </g>
      <ellipse cx="234" cy="260" rx="175" ry="15" fill="#22584F" opacity=".17" />
      <g fill="none" stroke="#155D58" strokeWidth="3" strokeLinecap="round">
        <path d="M109 231C97 190 60 163 55 141M346 215q38-28 65-85" />
      </g>
      <g fill={ref("page")}>
        <path d="M69 167Q45 164 42 130q30 5 27 37ZM81 183q-8-37 4-52 18 23-4 52ZM96 201q-30 7-58-20 27-11 58 20ZM379 180q7-39-5-49-19 18 5 49ZM393 164q33-13 34-45-32 11-34 45ZM366 197q20-28 59-24-26 29-59 24Z" />
      </g>
      <path
        d="M53 241l43-59q79-20 136 23 49-44 132-23l44 59q4 8-6 9l-139 12-19 13h-29l-19-13-135-12q-12-1-8-9Z"
        fill="#104642"
      />
      <path
        d="M59 239l39-59q78-20 134 22 49-43 129-22l41 59-7 4-133 13-19 11h-25l-17-11-134-13z"
        fill="#2D8475"
      />
      <path
        d="M70 238l37-66q71-20 124 23 48-43 122-23l37 66q-94-3-159 21-62-24-161-21Z"
        fill="#D6E3D7"
        stroke="#9CB7A6"
        strokeWidth="1.5"
      />
      <path d="M83 229l21-68q75-18 127 28v66q-56-32-148-26Z" fill={ref("left")} />
      <path d="M375 229l-17-68q-74-18-127 28v66q54-32 144-26Z" fill={ref("right")} />
      <path d="M78 233q95-3 148 23m159-23q-89-2-149 23" fill="none" stroke="#87A99E" strokeWidth="1.5" />
      <path d="M231 251c-9-63-30-92-86-126l-12 69q66 5 98 57Z" fill="#E7EDE2" />
      <path d="M231 252c-11-42-35-66-100-75l-15 41q81-2 115 34Z" fill={ref("left")} />
      <path d="M238 238q2-58 37-92l-5 64q-22 12-32 28Z" fill="#E1E9DF" />
      <path d="M234 250q19-65 96-73l13 40q-71-4-109 33Z" fill="#FAF8EF" />
      <g fill="none" stroke="#86AFAA" strokeWidth="2" strokeLinecap="round" opacity=".75">
        <path d="M267 218q24-15 55-16M274 206q18-11 46-13M134 200q27 1 47 11m-43-20q24 2 38 10" />
      </g>
      <path d="M315 225l20-1 14 46-13-5-9 10Z" fill="#DE814C" />
      <path d="M315 225l22-1 6 21-21 3Z" fill="#C95D30" opacity=".3" />
    </svg>
  );
}

export function PageArt() {
  return (
    <svg aria-hidden="true" className="page-art" viewBox="0 0 158 124" fill="none">
      <g strokeWidth="1.2" strokeLinecap="round" stroke="currentColor" opacity=".52">
        <path d="M11 84q39 21 58-14 19-34 43-23 20 10 33-17" strokeDasharray="2 5" />
        <path d="M19 41v11m-5-6h10m101 34v15m-7-8h14" />
      </g>
      <g transform="rotate(-13 79 60)">
        <rect x="39" y="28" width="66" height="80" rx="7" fill="#145E57" />
        <rect x="39" y="25" width="65" height="79" rx="6" fill="#88B8AA" />
        <path d="M46 25h52a5 5 0 0 1 5 5v69H45q-4 1-5 4V31q0-6 6-6Z" fill="#FFF7E3" />
        <path d="M44 24h55a5 5 0 0 1 5 5v66H46q-6 0-7 5V31q0-7 5-7Z" fill="#29877A" />
        <path d="M49 24v71" stroke="#57AC98" strokeWidth="2" />
        <path d="M86 97h10v17l-5-4-5 4Z" fill="#E58C3B" />
      </g>
      <g transform="rotate(11 91 58)">
        <path
          d="M75 16h34l14 15v46a5 5 0 0 1-5 5H75a5 5 0 0 1-5-5V21q0-5 5-5Z"
          fill="#FFFDF4"
          stroke="#8FBEB0"
          strokeWidth="1.3"
        />
        <path d="M108 16v11q0 5 5 5h10" fill="#DAEBE0" stroke="#8FBEB0" strokeWidth="1.3" />
        <path
          d="M81 41h21M81 50h30M81 59h27M81 68h16"
          stroke="#62A499"
          strokeWidth="2.2"
          strokeLinecap="round"
        />
      </g>
      <path d="M46 16q2 11 11 12-10 1-11 12-1-11-11-12 10-1 11-12Z" fill="#E5A34A" />
    </svg>
  );
}
