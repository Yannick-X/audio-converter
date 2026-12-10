import Foundation

/// Retains all selected roots across separate drops, including an in-flight scan.
struct ImportQueue {
    private(set) var roots: [URL] = []

    mutating func append(_ urls: [URL]) -> [URL] {
        var seen = Set(roots.map { $0.path })
        for url in urls {
            let canonical = url.standardizedFileURL.resolvingSymlinksInPath()
            if seen.insert(canonical.path).inserted { roots.append(canonical) }
        }
        return roots
    }

    mutating func reset() { roots.removeAll() }
}
