import { Link } from "react-router-dom";

import { useAuth } from "../../features/auth/AuthContext";

const CARDS = [
  {
    title: "开始一次对话",
    body: "说说今天发生了什么，或只是此刻的感受。",
    to: "/chat",
    action: "进入对话",
  },
  {
    title: "情绪记录",
    body: "记录情绪与事件，帮助自己看见变化。",
    to: "",
    action: "即将开放",
  },
  {
    title: "练习工具",
    body: "呼吸、正念、情绪识别等自助练习。",
    to: "",
    action: "即将开放",
  },
];

export function HomePage() {
  const { me } = useAuth();
  return (
    <div className="mx-auto w-full max-w-4xl px-6 py-10">
      <p className="text-xs tracking-[0.3em] text-brand uppercase">今日</p>
      <h1 className="mt-3 text-2xl font-semibold">
        {me?.nickname ? `你好，${me.nickname}` : "你好"}
      </h1>
      <p className="mt-2 max-w-xl text-sm text-muted">
        这里不做诊断、不开处方，也不替代专业帮助。你可以按自己的节奏使用。
      </p>
      <div className="mt-8 grid gap-4 sm:grid-cols-3">
        {CARDS.map((card) => (
          <div
            key={card.title}
            className="flex flex-col rounded-2xl border border-line bg-surface p-5"
          >
            <h2 className="text-base font-medium">{card.title}</h2>
            <p className="mt-2 flex-1 text-sm text-muted">{card.body}</p>
            {card.to ? (
              <Link
                to={card.to}
                className="mt-4 inline-flex w-fit rounded-lg bg-brand px-3 py-1.5 text-sm text-white"
              >
                {card.action}
              </Link>
            ) : (
              <span className="mt-4 inline-flex w-fit rounded-lg bg-canvas px-3 py-1.5 text-sm text-muted">
                {card.action}
              </span>
            )}
          </div>
        ))}
      </div>
      <p className="mt-10 rounded-xl bg-brand-soft/60 px-4 py-3 text-xs text-brand">
        如果出现危机或伤害自己的想法，请优先联系当地紧急服务或可信任的专业人员。
      </p>
    </div>
  );
}
