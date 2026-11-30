#import <UIKit/UIKit.h>
#import <WebKit/WebKit.h>

@interface PreviewController : UIViewController <WKNavigationDelegate>
@property(nonatomic, strong) WKWebView *webView;
@end

@implementation PreviewController
- (void)loadView {
    self.webView = [[WKWebView alloc] initWithFrame:CGRectZero];
    self.webView.navigationDelegate = self;
    self.view = self.webView;
    NSURL *page = [[NSBundle mainBundle] URLForResource:@"page" withExtension:@"html"];
    [self.webView loadFileURL:page allowingReadAccessToURL:page];
}

- (void)webView:(WKWebView *)view didFinishNavigation:(WKNavigation *)navigation {
    NSString *selector = [[NSBundle mainBundle] objectForInfoDictionaryKey:@"PreviewElement"];
    NSString *query = [NSString stringWithFormat:
        @"(() => { const nodes = document.querySelectorAll('#%@');"
         " return {count:nodes.length,text:nodes.length===1?nodes[0].textContent:''}; })()", selector];
    [view evaluateJavaScript:query completionHandler:^(id result, NSError *error) {
        NSDictionary *receipt = error ? @{@"error":error.localizedDescription} : result;
        if (!receipt) return;
        NSData *data = [NSJSONSerialization dataWithJSONObject:receipt options:0 error:nil];
        NSURL *directory = [[[NSFileManager defaultManager] URLsForDirectory:NSDocumentDirectory
            inDomains:NSUserDomainMask] firstObject];
        NSString *token = [[NSUserDefaults standardUserDefaults] stringForKey:@"BeaverLoopReceipt"];
        if (!token.length) return;
        NSString *name = [NSString stringWithFormat:@"beaverloop-%@.json", token];
        [data writeToURL:[directory URLByAppendingPathComponent:name] atomically:YES];
    }];
}
@end

@interface PreviewScene : UIResponder <UIWindowSceneDelegate>
@property(nonatomic, strong) UIWindow *window;
@end

@implementation PreviewScene
- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session
       options:(UISceneConnectionOptions *)options {
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.rootViewController = [[PreviewController alloc] init];
    [self.window makeKeyAndVisible];
}
@end

@interface AppDelegate : UIResponder <UIApplicationDelegate>
@end

@implementation AppDelegate
@end

int main(int argc, char **argv) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass(AppDelegate.class));
    }
}
