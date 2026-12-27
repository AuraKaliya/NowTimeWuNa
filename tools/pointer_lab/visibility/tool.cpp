// 独立工具进程，仅接收固定长度的数值配置及有序步号。与宿主之间没有回写通道。
#include "geometry.h"
#include <QApplication>
#include <QDial>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMouseEvent>
#include <QScrollBar>
#include <QScreen>
#include <QSlider>
#include <QStyle>
#include <cmath>
#include <cstdio>
#include <memory>
#include <windows.h>

namespace {
double report(QJsonObject row) {
    const double at=stampMs();
    row["at"]=at;
    std::puts(QJsonDocument(row).toJson(QJsonDocument::Compact).constData());
    std::fflush(stdout);
    return at;
}

// Qt 5、6 共用标准鼠标处理方法。工具只属于这个离屏进程，宿主无法枚举到它。
template<class Base> struct Local final : Base {
    bool advance(int k,const QPoint &p) {
        const auto type=k==0 ? QEvent::MouseButtonPress : k==13 ? QEvent::MouseButtonRelease : QEvent::MouseMove;
        QMouseEvent event(type,p,p,this->mapToGlobal(p),k && k<13 ? Qt::NoButton : Qt::LeftButton,
                          k==13 ? Qt::NoButton : Qt::LeftButton,Qt::NoModifier);
        if (k==0) this->mousePressEvent(&event);
        else if (k==13) this->mouseReleaseEvent(&event);
        else this->mouseMoveEvent(&event);
        return event.isAccepted();
    }
};

struct Tool {
    std::unique_ptr<QAbstractSlider> widget;
    QPoint start,delta;

    bool create(const QJsonArray &a) {
        if (a.size()!=18) return false;
        int x[18];
        for (int i=0;i<18;++i) {
            if (!a[i].isDouble() || std::abs(a[i].toDouble())>1000000 || a[i].toInt()!=a[i].toDouble())
                return false;
            x[i]=a[i].toInt();
        }
        if (x[0]<0 || x[0]>2 || x[1]<6 || x[2]<6 || x[1]>2048 || x[2]>2048
            || (x[3]!=Qt::Horizontal && x[3]!=Qt::Vertical) || x[4]<0 || x[4]>1
            || x[5]>=x[6] || x[7]<x[5] || x[7]>x[6] || x[8]<0 || x[9]<0) return false;
        for (int i=10;i<14;++i) if (x[i]!=0 && x[i]!=1) return false;
        if (x[0]==0) widget.reset(new Local<QSlider>);
        else if (x[0]==1) {
            auto *dial=new Local<QDial>;
            dial->setWrapping(x[12]);
            dial->setNotchesVisible(x[13]);
            widget.reset(dial);
        } else widget.reset(new Local<QScrollBar>);
        widget->setAttribute(Qt::WA_DontShowOnScreen);
        widget->resize(x[1],x[2]);
        widget->setOrientation(Qt::Orientation(x[3]));
        widget->setLayoutDirection(Qt::LayoutDirection(x[4]));
        widget->setRange(x[5],x[6]);
        widget->setSingleStep(x[8]);
        widget->setPageStep(x[9]);
        widget->setInvertedAppearance(x[10]);
        widget->setInvertedControls(x[11]);
        widget->setValue(x[7]);
        start=QPoint(x[14],x[15]);
        delta=QPoint(x[16],x[17])-start;
        return !delta.isNull() && widget->rect().contains(start) && widget->rect().contains(start+delta);
    }

    bool advance(int k) {
        const int step=qMin(k,12);
        const QPoint p=start+QPoint(step*delta.x()/12,step*delta.y()/12);
        if (auto *s=dynamic_cast<Local<QSlider> *>(widget.get())) return s->advance(k,p);
        if (auto *d=dynamic_cast<Local<QDial> *>(widget.get())) return d->advance(k,p);
        return static_cast<Local<QScrollBar> *>(widget.get())->advance(k,p);
    }
};
} // namespace

int main(int argc,char **argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
    if (argc!=1 || qgetenv("NOWTIME_DRAFT")!="28" || qgetenv("QT_QPA_PLATFORM")!="offscreen"
        || qgetenv("QT_QUICK_BACKEND")!="software" || qgetenv("QSG_RHI_BACKEND")!="software"
        || !qgetenv("QT_QPA_GENERIC_PLUGINS").isEmpty() || QByteArray(qVersion())!=QT_VERSION_STR) return 2;
    QCoreApplication::setAttribute(Qt::AA_UseSoftwareOpenGL);
    QApplication app(argc,argv);
    if (app.platformName()!="offscreen" || !app.setStyle("Fusion")) return 3;
    report({{"event","ready"},{"qt",qVersion()}});
    QJsonArray profiles,values,measure,actual;
    bool compatible=false,expired=false;
    double completed=0;
    Tool tool;
    int received=0;
    char line[1800];
    while (std::fgets(line,sizeof(line),stdin)) {
        const auto packet=QJsonDocument::fromJson(line).object();
        const QString event=packet["event"].toString();
        if (event=="begin" && profiles.isEmpty()) {
            profiles=packet["profiles"].toArray();
            measure=packet["measure"].toArray();
            compatible=packet["qt"].toString()==QString::fromLatin1(qVersion())
                && packet["style"].toString()==app.style()->objectName();
            if (profiles.size()!=measure.size() || profiles.size()<1 || profiles.size()>3
                || packet["scale"].toDouble()!=app.primaryScreen()->devicePixelRatio()) return 4;
        } else if (event=="advance") {
            if (received!=packet["number"].toInt(-1) || received>=14*profiles.size()) return 5;
            // 不补发积压帧。每一步必须在当次有效时隙内执行，下一条许可再核对真实结束时间。
            const double issued=packet["at"].toDouble(-1);
            const double now=stampMs();
            if (expired || issued<=0 || now<issued || completed>=issued || now-issued>=7.0) {
                expired=true;
                tool.widget.reset();
                ++received;
                continue;
            }
            const int k=received%14;
            if (!k && !tool.create(profiles[received/14].toArray())) return 6;
            if (!k) {
                const auto g=geometry(*tool.widget);
                actual.append(g);
                compatible=compatible && g==measure.at(received/14).toArray();
            }
            if (!tool.advance(k)) return 7;
            const auto *w=tool.widget.get();
            const QJsonArray v{w->value(),w->sliderPosition(),w->isSliderDown()};
            completed=report({{"event","frame"},{"number",received},{"state",v}});
            if (k==13) {
                values.append(w->value());
                tool.widget.reset();
            }
            ++received;
        } else if (event=="end") {
            // 任何中途失效都丢弃全组；即使完成也只输出预演候选，不接受发布指令。
            if (completed>=packet["at"].toDouble(-1)) expired=true;
            const bool keep=!expired && compatible && packet["reason"]=="preview" && !profiles.isEmpty() && received==14*profiles.size();
            if (!keep) values=QJsonArray{};
            tool.widget.reset();
            report({{"event","closed"},{"steps",received},{"compatible",compatible},{"expired",expired},{"measure",actual},{"preview",values},{"liveTools",0}});
            return 0;
        } else return 8;
    }
    return 9;
}
